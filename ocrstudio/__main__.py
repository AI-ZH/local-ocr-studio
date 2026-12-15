"""支持 `python -m ocrstudio ...`。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())