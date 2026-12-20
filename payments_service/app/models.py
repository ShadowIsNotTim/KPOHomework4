from __future__ import annotations


def account_to_dict(row: dict) -> dict:
    return {
        "user_id": row["user_id"],
        "balance": row["balance"],
    }
