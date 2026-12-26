"""One binary, with a Qt-free worker entry point."""
import sys

if __name__ == '__main__':
    args = sys.argv[1:]
    if args == ['--service']:
        from src.gui.portable import main
        sys.exit(main(args))
    from src.gui.setup import dispatch
    sys.exit(dispatch(args))