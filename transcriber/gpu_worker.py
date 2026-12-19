import sys

from .gpu_ownership import GpuOwnershipError, verify_worker


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "narrator":
        return 1
    role, *arguments = args
    try:
        verify_worker(role)
    except GpuOwnershipError as error:
        print(str(error), file=sys.stderr)
        return 1
    if arguments and arguments[0] == "mlx-targeted-repair":
        from .narrator_targeted_repair import main as run
        return run(arguments[1:])
    if arguments and arguments[0] == "mlx-recovery-trial":
        from .narrator_recovery_trial import main as run
        return run(arguments[1:])
    if arguments and arguments[0] == "mlx-policy":
        from .narrator_n5 import main as run
        return run(arguments[1:])
    if arguments and arguments[0] == "mlx":
        from .narrator_mlx import main as run
        return run(arguments[1:])
    from .narrator_breeze import main as run
    return run(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
