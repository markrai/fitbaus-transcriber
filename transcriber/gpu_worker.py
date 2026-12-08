import sys

from .gpu_ownership import GpuOwnershipError, verify_worker


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("heavy", "narrator"):
        return 1
    role, *arguments = args
    try:
        verify_worker(role)
    except GpuOwnershipError as error:
        print(str(error), file=sys.stderr)
        return 1
    if role == "heavy":
        from .workbench.server import main as run
        return run(arguments, default_work_dir=None)
    from .narrator_breeze import main as run
    return run(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
