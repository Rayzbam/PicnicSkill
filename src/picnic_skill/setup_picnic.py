import getpass
import os
import sys

from python_picnic_api2 import Picnic2FARequired, PicnicAPI, PicnicAuthError

from picnic_skill.picnic import (
    PicnicSession,
    PicnicSessionFile,
    configure_request_timeout,
)


def main():
    if not sys.stdin.isatty():
        raise SystemExit("Cette configuration doit être lancée dans un terminal interactif.")
    session_path = os.environ.get(
        "PICNIC_SESSION_FILE", "/data/picnic-session.json"
    )
    username = input("E-mail Picnic : ").strip()
    password = getpass.getpass("Mot de passe Picnic : ")
    if not username or not password:
        raise SystemExit("L'adresse e-mail et le mot de passe sont obligatoires.")
    client = PicnicAPI(country_code="FR")
    configure_request_timeout(client.session)
    try:
        try:
            client.login(username, password)
        except Picnic2FARequired:
            client.generate_2fa_code(channel="SMS")
            code = getpass.getpass("Code reçu par SMS : ").strip()
            client.verify_2fa_code(code)
        if not client.session.auth_token:
            raise PicnicAuthError("Picnic did not return an authenticated session")
        PicnicSessionFile(session_path).save(
            PicnicSession(
                auth_token=client.session.auth_token,
                device_id=client.device_id,
            )
        )
    finally:
        client.session.close()
    print("Session Picnic enregistrée dans le volume privé du service.")


if __name__ == "__main__":
    main()
