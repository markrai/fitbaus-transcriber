import getpass
import warnings

from .coordinator import Library


def authenticate(address, source_id):
    print("Audiobookshelf authentication")
    print("  1) Username and password (default)")
    print("  2) API key or access token")
    choice = input("Choose [1/2]: ").strip()
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        if choice in ("", "1"):
            username = input("Audiobookshelf username: ").strip()
            password = getpass.getpass("Audiobookshelf password: ")
            try:
                return Library.login(address, source_id, username, password)
            finally:
                del password
        if choice == "2":
            return Library(address, source_id, getpass.getpass("Audiobookshelf API key or access token: "))
    raise ValueError("Invalid authentication choice")
