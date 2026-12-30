import argparse
import subprocess

from scripts import gpu_sdk as gpu

from . import KINDS, KUBE, attach, launch, stop


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Private GPU workspace on the current kubectl context"
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for kind in KINDS:
        run = actions.add_parser(kind)
        run.add_argument("--machine", required=True, choices=gpu.LAB_NODES)
        run.add_argument("--image", required=True)
        run.add_argument("--resume")
        run.add_argument("--hours", type=float, default=1)
        run.add_argument("--memory", type=int, default=2)
        run.add_argument("--port", type=int, default=8888)
    actions.add_parser("stop").add_argument("job")
    connect = actions.add_parser("attach")
    connect.add_argument("job")
    connect.add_argument("--port", type=int, default=8888)
    args = parser.parse_args()
    for verb, resource in (
        ("get", "pods"),
        ("create", "pods/exec"),
        ("create", "pods/portforward"),
    ):
        if args.action == "stop" and resource == "pods/portforward":
            continue
        base, _, sub = resource.partition("/")
        extra = ["--subresource=" + sub] if sub else []
        subprocess.run(
            [*KUBE, "auth", "can-i", verb, base, *extra, "--quiet"],
            check=True,
            timeout=30,
        )
    client = gpu.Client()
    if args.action == "stop":
        stop(client.job(args.job))
        print("Verified workspace", args.job)
        return
    if not 1024 <= args.port <= 65535:
        parser.error("invalid local port")
    job = (
        client.job(args.job)
        if args.action == "attach"
        else launch(
            client,
            args.action,
            args.machine,
            args.image,
            hours=args.hours,
            memory=args.memory,
            resume=args.resume,
        )
    )
    print("Workspace job", job.id, flush=True)
    attach(job, args.port)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (gpu.Error, OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
