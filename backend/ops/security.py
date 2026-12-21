import hashlib
import hmac
import secrets


def hash_password(password):
    salt = secrets.token_bytes(16)
    return (
        "pbkdf2_sha256:310000:"
        + salt.hex()
        + ":"
        + hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310000).hex()
    )


def verify_password(password, encoded):
    try:
        algorithm, rounds, salt, digest = encoded.split(":")
        return algorithm == "pbkdf2_sha256" and hmac.compare_digest(
            hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds)).hex(), digest
        )
    except (ValueError, AttributeError):
        return False
