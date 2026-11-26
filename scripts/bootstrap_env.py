#!/usr/bin/env python3
"""
One-shot secure `.env` generator for a fresh Digital Life deployment.

Usage:
    python3 scripts/bootstrap_env.py --domain life.example.com --email owner@example.com

Requirements:
    Python 3.10+ (uses `bcrypt` and `cryptography` if installed, or pure-stdlib fallback for Fernet key;
    if `bcrypt` is not installed on host, prints the exact Docker one-liner to hash your Vault password).
"""
import argparse
import base64
import getpass
import os
import secrets
import stat
import sys
from pathlib import Path


def generate_fernet_key() -> str:
    # Fernet key is simply 32 cryptographically random bytes encoded with URL-safe base64
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")


def hash_bcrypt_b64(password: str) -> str:
    try:
        import bcrypt
    except ImportError:
        print(
            "\n[!] Host Python does not have `bcrypt` installed.\n"
            "    Install it (`pip install bcrypt`) or run inside Docker:\n"
            "    docker run --rm python:3.12-slim sh -c \"pip install -q bcrypt && python3 -c "
            "'import bcrypt, base64; print(base64.b64encode(bcrypt.hashpw(b\\\"YOUR_VAULT_PASSWORD\\\", bcrypt.gensalt(12))).decode())'\"\n",
            file=sys.stderr,
        )
        return "REPLACE_WITH_B64_BCRYPT_HASH"
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12))
    return base64.b64encode(hashed).decode("ascii")


def main():
    parser = argparse.ArgumentParser(description="Generate a secure .env file for AI Digital Life.")
    parser.add_argument("--email", default="owner@example.com", help="Email for VAPID claims & Vault TOTP label")
    parser.add_argument("--tz", default="Asia/Shanghai", help="IANA timezone (default: Asia/Shanghai)")
    parser.add_argument("--output", default=".env", help="Target env file path (default: .env)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing .env file")
    args = parser.parse_args()

    out_path = Path(args.output)
    if out_path.exists() and not args.force:
        print(f"[!] {out_path} already exists. Use --force to overwrite.", file=sys.stderr)
        sys.exit(1)

    vault_pw = getpass.getpass("Set initial Vault (/vault/) Master Password (leave blank to auto-generate): ").strip()
    if not vault_pw:
        vault_pw = secrets.token_urlsafe(18)
        auto_generated_pw = True
    else:
        auto_generated_pw = False

    pg_password = secrets.token_urlsafe(24)
    master_key = generate_fernet_key()
    jwt_secret = secrets.token_hex(32)
    origin_invite = f"ORIGIN-{secrets.token_hex(4).upper()}"
    vault_hash_b64 = hash_bcrypt_b64(vault_pw)

    content = (
        f"POSTGRES_PASSWORD={pg_password}\n"
        f"MASTER_ENCRYPTION_KEY={master_key}\n"
        f"APP_JWT_SECRET={jwt_secret}\n"
        f"ORIGIN_INVITE_CODE={origin_invite}\n"
        f"VAULT_BOOTSTRAP_HASH_B64={vault_hash_b64}\n"
        f"VAPID_SUBJECT_EMAIL={args.email}\n"
        f"VAULT_TOTP_ACCOUNT={args.email}\n"
        f"TZ={args.tz}\n"
    )

    out_path.write_text(content, encoding="utf-8")
    os.chmod(out_path, stat.S_IRUSR | stat.S_IWUSR)

    print("\n=== Bootstrap Complete ===")
    print(f"Wrote {out_path} (mode 0600)")
    print(f"Origin Bond Invite Code : {origin_invite}")
    if auto_generated_pw:
        print(f"Vault Master Password   : {vault_pw}   (save this safely, it will not be shown again!)")
    else:
        print("Vault Master Password   : (hashed from your input)")
    print("\nNext steps:")
    print("  1. docker compose up -d --build")
    print("  2. Configure Caddy using Caddyfile.example")
    print("  3. Open https://<your-domain>/vault/ to configure your Gemini/OpenAI API keys")
    print("  4. Open https://<your-domain>/ and register with your Origin Bond invite code")


if __name__ == "__main__":
    main()
