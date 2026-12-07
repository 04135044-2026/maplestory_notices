"""Install the inherited pytest database guard before child application imports."""

import os
import sys

try:
    from database_guard import install

    install()
except BaseException:
    sys.stderr.write("pytest database guard failed to initialize; child stopped\n")
    os._exit(78)
