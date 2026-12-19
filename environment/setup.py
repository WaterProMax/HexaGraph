import pathlib, subprocess, sys, venv
root = pathlib.Path(__file__).resolve().parents[1]
venv.EnvBuilder(with_pip=True).create(root / '.venv')
python = root / '.venv' / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(root / 'environment/requirements-dev.txt')], check=True)
