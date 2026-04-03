# Entry point for `python -m ocp_topology_tool`.
# Delegates immediately to cli.main() so all argument parsing and
# orchestration logic stays in cli.py.
from ocp_topology_tool.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
