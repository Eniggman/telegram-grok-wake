"""tg-secrets: write or show the durable secrets-file fallback.

  tg-secrets save      copy non-empty *_ENV values from the environment into
                       the secrets file (merge; names only on stdout)
  tg-secrets status    names only: present in the environment and/or the file

Never prints secret values.
"""

from __future__ import annotations

import sys

from .config import ConfigError
from .secretsfile import save_from_env, status_lines


def main(argv=None, environ=None) -> int:
    import os
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    env = dict(os.environ if environ is None else environ)
    try:
        if cmd == "save":
            code, lines = save_from_env(env)
        elif cmd in ("status", "show"):
            lines = status_lines(env)
            code = 0
        else:
            print(__doc__, file=sys.stderr)
            return 64
    except ConfigError as e:
        print(f"tg-secrets: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"tg-secrets: cannot update the secrets file ({e.strerror or type(e).__name__})",
              file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
