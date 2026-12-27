"""Open the manager workspace backed by the shared application."""
from pathlib import Path
import runpy
import sys

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
sys.argv = [str(root / 'main.py'), '--panel', 'manager', *sys.argv[1:]]
runpy.run_path(str(root / 'main.py'), run_name='__main__')
