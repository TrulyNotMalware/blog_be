import bcrypt

# bcrypt >= 5 raises ValueError above 72 bytes where older versions truncated silently.
# Truncating here avoids a 500 and keeps hashes made by those versions verifiable.
_BCRYPT_MAX_BYTES = 72


def _encode(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_encode(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    return bcrypt.checkpw(_encode(password), hashed.encode("utf-8"))
