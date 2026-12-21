"""Provision an optional Forgejo 15 login source without secrets in process arguments."""

import json
import sqlite3
import sys
from pathlib import Path

DISCOVERY = (
    "https://auth.rupan.dev/application/o/forgejo/.well-known/openid-configuration"
)


def provision(db: sqlite3.Connection, credentials: dict[str, str]) -> None:
    if set(credentials) != {"ClientID", "ClientSecret"} or not all(
        isinstance(value, str) and value.strip() for value in credentials.values()
    ):
        raise ValueError("Invalid Forgejo OIDC credentials")
    config = {
        **credentials,
        "Provider": "openidConnect",
        "OpenIDConnectAutoDiscoveryURL": DISCOVERY,
        "Scopes": ["openid", "profile", "email"],
    }
    # models/auth/source.go defines OAuth2 as type 6. Never alter a source
    # that an administrator has disabled, rotated or configured differently.
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT type,is_active,cfg FROM login_source WHERE lower(name)='authentik'"
        ).fetchall()
        if existing:
            if existing != [(6, 1, json.dumps(config, sort_keys=True))]:
                raise ValueError("Review existing Authentik login source")
            return
        db.execute(
            """INSERT INTO login_source
               (type,name,is_active,is_sync_enabled,cfg,created_unix,updated_unix)
               VALUES (6,'Authentik',1,0,?,unixepoch(),unixepoch())""",
            (json.dumps(config, sort_keys=True),),
        )


if __name__ == "__main__":
    database, secret = map(Path, sys.argv[1:])
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=rw", uri=True)
    provision(connection, json.loads(secret.read_text()))
