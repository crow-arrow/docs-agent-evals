"""ALTCHA: the visitor's browser solves a small task before a question costs money."""

import secrets
import time

import altcha

ALGORITHM = "PBKDF2/SHA-256"
COST = 5000
FEWEST_STEPS = 1000
MOST_STEPS = 2000
SECONDS_TO_SOLVE = 10 * 60


def new_challenge(key: bytes) -> dict:
    return altcha.create_challenge(
        ALGORITHM,
        COST,
        counter=FEWEST_STEPS + secrets.randbelow(MOST_STEPS - FEWEST_STEPS),
        expires_at=int(time.time()) + SECONDS_TO_SOLVE,
        hmac_secret=key,
        hmac_key_secret=key,
    ).to_dict()


def solved_challenge(encoded: str, key: bytes) -> str | None:
    """Return the id of the challenge that this proof solves, or None if the proof is not valid."""
    try:
        payload = altcha.Payload.from_base64(encoded)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    result = altcha.verify_solution(payload, hmac_secret=key, hmac_key_secret=key)
    return payload.challenge.parameters.nonce if result.verified else None
