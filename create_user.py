"""Provision a Reader account from a trusted terminal."""

from argparse import ArgumentParser
from getpass import getpass

from sqlalchemy.dialects.postgresql import insert

from database import SessionLocal
from models import User
from utils.password import hash_password


def create_user(username: str, password: str):
    username = username.strip()
    if not 3 <= len(username) <= 50 or not 8 <= len(password) <= 256:
        raise ValueError("Use 3–50 characters for the username and 8–256 for the password.")
    password_hash = hash_password(password)
    if not password_hash:
        raise RuntimeError("Password hashing failed.")
    with SessionLocal.begin() as session:
        user_id = session.scalar(
            insert(User).values(username=username, password_hash=password_hash)
            .on_conflict_do_nothing(index_elements=[User.username]).returning(User.id_user)
        )
        if user_id is None:
            raise ValueError("That username is already in use.")
        return user_id


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("username")
    args = parser.parse_args()
    password = getpass("Password: ")
    if password != getpass("Confirm password: "):
        parser.error("The passwords must match.")
    try:
        create_user(args.username, password)
    except ValueError as exc:
        parser.error(str(exc))
    print("Account created.")
