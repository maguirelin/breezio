# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Encryption at rest for tax file numbers and bank account numbers.

Two keys, both AES-256-GCM:

- the installation key, a file in Celerp's data directory readable only by the
  account that runs Celerp. It never enters the database or a company backup;
- one data key per company, stored in aupay_keys wrapped (encrypted) by the
  installation key.

Ciphertext is "v1:" + base64(nonce || ciphertext+tag), with the company id bound
as associated data, so a value copied into another company's row will not decrypt.

A company restored on another installation has no aupay_keys row (the table is
excluded from backups), so its stored TFNs and bank numbers read as unavailable
and must be re-entered. That is the intended trade: a backup file alone never
carries what is needed to read them.
"""
from __future__ import annotations

import base64
import os
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.ext.asyncio import AsyncSession

from breezio_au_payroll.models import CompanyKey

PREFIX = "v1:"
KEY_FILE = "breezio-au-payroll/installation.key"


class VaultUnavailable(Exception):
    """The key needed to read a stored value is not on this installation."""


def _data_dir() -> Path:
    from celerp.config import settings
    return Path(settings.data_dir)


def installation_key(data_dir: Path | None = None) -> bytes:
    """Read the installation key, creating it (mode 0600) the first time."""
    path = (data_dir or _data_dir()) / KEY_FILE
    if path.exists():
        key = path.read_bytes()
        if len(key) != 32:
            raise VaultUnavailable(f"{path} is not a 32-byte key")
        return key
    path.parent.mkdir(parents=True, exist_ok=True)
    key = AESGCM.generate_key(bit_length=256)
    path.touch(mode=0o600, exist_ok=False)   # fails if another process made it first
    path.chmod(0o600)
    path.write_bytes(key)
    return key


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad)


async def _company_key(session: AsyncSession, company_id: uuid.UUID, *, create: bool) -> bytes:
    aad = company_id.bytes
    row = await session.get(CompanyKey, company_id)
    if row is None:
        if not create:
            raise VaultUnavailable("this company has no payroll data key on this installation")
        dek = AESGCM.generate_key(bit_length=256)
        session.add(CompanyKey(company_id=company_id,
                               wrapped_key=_seal(installation_key(), dek, aad)))
        await session.flush()
        return dek
    try:
        return _open(installation_key(), row.wrapped_key, aad)
    except Exception as exc:  # InvalidTag: a key from another installation
        raise VaultUnavailable("the payroll data key was made on another installation") from exc


async def encrypt(session: AsyncSession, company_id: uuid.UUID, plaintext: str) -> str:
    dek = await _company_key(session, company_id, create=True)
    blob = _seal(dek, plaintext.encode("utf-8"), company_id.bytes)
    return PREFIX + base64.b64encode(blob).decode("ascii")


async def decrypt(session: AsyncSession, company_id: uuid.UUID, token: str) -> str:
    if not token.startswith(PREFIX):
        raise VaultUnavailable("unrecognised ciphertext")
    dek = await _company_key(session, company_id, create=False)
    try:
        return _open(dek, base64.b64decode(token[len(PREFIX):]), company_id.bytes).decode("utf-8")
    except Exception as exc:
        raise VaultUnavailable("the stored value could not be decrypted") from exc


def last3(value: str) -> str:
    digits = "".join(ch for ch in value if ch.isdigit())
    return digits[-3:]
