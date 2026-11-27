from helysium._version import __version__
from helysium.parser import parse_args
from helysium.utils.hypr import HyprlandIPCError
from helysium.utils.io import fatal, log
from helysium.utils.version import print_version

__all__ = ["__version__", "main"]


def main() -> None:
    try:
        parser, args = parse_args()
        if args.version:
            print_version()
        elif "cls" in args:
            args.cls(args).run()
        else:
            parser.print_help()
    except (HyprlandIPCError, ValueError) as exc:
        fatal(str(exc))
    except KeyboardInterrupt:
        log("Exiting...")
