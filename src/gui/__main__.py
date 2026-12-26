import argparse
from .app import launch

parser = argparse.ArgumentParser()
parser.add_argument('--demo', action='store_true')
parser.add_argument('--tray', action='store_true')
args = parser.parse_args()
raise SystemExit(launch(demo=args.demo, hidden=args.tray))