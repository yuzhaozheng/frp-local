"""支持 `python -m frp_panel`。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
