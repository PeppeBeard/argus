"""Manage Argus board accounts. Run in a terminal on the board PC:

  python argus-user.py add <name>      create an account (asks for password twice)
  python argus-user.py passwd <name>   change a password
  python argus-user.py remove <name>   delete an account
  python argus-user.py list            show account names

Passwords are typed into a hidden prompt and stored only as salted scrypt
hashes in %APPDATA%\\Argus\\auth\\users.json. The board picks changes up on the
next login attempt; no restart needed.
"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lanes"))
import overwatch_auth as A  # noqa: E402

MIN_LEN = 8


def ask_pw():
    while True:
        p1 = getpass.getpass("New password: ")
        if len(p1) < MIN_LEN:
            print(f"Too short (at least {MIN_LEN} characters).")
            continue
        if getpass.getpass("Again: ") != p1:
            print("They don't match, try again.")
            continue
        return p1


def main(argv):
    if len(argv) < 2 or argv[1] not in ("add", "passwd", "remove", "list"):
        print(__doc__)
        return 2
    try:
        users = A.load_users()
    except Exception as e:
        print(f"Can't read {A.USERS_FILE} ({e}).\nThe board stays LOCKED while "
              "it is unreadable. Move it aside, then run 'add' again.")
        return 1
    cmd = argv[1]
    if cmd == "list":
        for u, r in sorted(users.items()):
            print(f"{u}  (created {r.get('created', '?')})")
        if not users:
            print("(no accounts yet)")
        return 0
    if len(argv) < 3 or not A.valid_username(argv[2]):
        print("Give a username: letters, digits, . _ - (max 32).")
        return 2
    name = argv[2]
    if cmd == "add":
        if name in users:
            print(f"{name} already exists (use passwd).")
            return 1
        users[name] = A.make_record(ask_pw())
    elif cmd == "passwd":
        if name not in users:
            print(f"No account {name}.")
            return 1
        users[name] = A.make_record(ask_pw())
    elif cmd == "remove":
        if name not in users:
            print(f"No account {name}.")
            return 1
        if len(users) == 1:
            print("That's the last account; the board would be locked for good. Add another first.")
            return 1
        del users[name]
    first = not A.load_users()
    A.save_users(users)
    print(f"{cmd} {name}: done. Accounts: {', '.join(sorted(users))}")
    if first:
        print("The board lock is now ON: the board shows the login screen "
              "within 5 seconds.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
