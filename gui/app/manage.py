"""
Command-line user management (run inside the GUI container, see ./onair create-admin).

  python manage.py create-admin          interactive: email, username, password
  python manage.py list
  python manage.py reset-password EMAIL
  python manage.py reset-2fa EMAIL       lost phone: the user sets up the authenticator again at the next sign-in
"""
import asyncio
import getpass
import sys

from sqlalchemy import select

from auth import User, UserCreate, UserManager, init_db, session_maker
from fastapi_users.exceptions import InvalidPasswordException, UserAlreadyExists
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase


def ask_password() -> str:
    while True:
        p1 = getpass.getpass("Password (at least 10 characters): ")
        p2 = getpass.getpass("Repeat the password: ")
        if p1 == p2:
            return p1
        print("The passwords do not match, try again.")


async def main(cmd: str, args: list[str]):
    await init_db()
    async with session_maker() as s:
        manager = UserManager(SQLAlchemyUserDatabase(s, User))
        if cmd == "create-admin":
            email = input("Email: ").strip()
            username = input("Username: ").strip().lower()
            name = input("Full name: ").strip()
            try:
                u = await manager.create(UserCreate(email=email, username=username, full_name=name,
                                                    password=ask_password(), is_active=True,
                                                    is_superuser=True, is_verified=True))
                print(f"Administrator created: {u.username} <{u.email}>")
            except UserAlreadyExists:
                sys.exit("A user with this email already exists.")
            except InvalidPasswordException as e:
                sys.exit(f"Invalid password: {e.reason}")
        elif cmd == "list":
            for u in (await s.execute(select(User).order_by(User.created))).scalars():
                state = "admin" if u.is_superuser else ("active" if u.is_active else "pending")
                print(f"{u.username:20} {u.email:35} {state}")
        elif cmd == "reset-password" and args:
            u = await manager.get_by_email(args[0])
            from auth import UserUpdate
            await manager.update(UserUpdate(password=ask_password()), u, safe=False)
            print("Password updated.")
        elif cmd == "reset-2fa" and args:
            u = await manager.get_by_email(args[0])
            await manager.user_db.update(u, {"totp_enabled": False, "totp_secret": "", "totp_last": 0, "recovery_codes": ""})
            print("Two-factor authentication reset: it will be set up again at the next sign-in.")
        else:
            sys.exit(__doc__)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "", sys.argv[2:]))
