from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.env_loader import load_project_env

load_project_env()

from app.services.email_service import (
    EMAIL_RE,
    EmailConfigurationError,
    EmailDeliveryError,
    get_email_config,
    send_smtp_email,
)


def main() -> int:
    cfg = get_email_config()
    if not cfg.username or not EMAIL_RE.match(cfg.username):
        print("Error: KRISHISETU_EMAIL_USERNAME is missing or not a valid email address.")
        return 1

    try:
        send_smtp_email(
            to_email=cfg.username,
            subject="KrishiSetu Gmail SMTP Verification",
            body_text=(
                "This is a one-time KrishiSetu Gmail SMTP configuration verification email.\n"
                "No farmer profiles or notification events were accessed."
            ),
            config=cfg,
        )
    except (EmailConfigurationError, EmailDeliveryError) as exc:
        print(f"Verification failed: {exc}")
        return 1

    print(
        f"Verification email sent successfully via {cfg.host}:{cfg.port} "
        f"(TLS={'enabled' if cfg.use_tls else 'disabled'})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
