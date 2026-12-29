# The helper friends install (gitops/gpu-hub/app/gpu_pool_cli.py) with a real
# Docker, firewall and hub. The machine `home` stands for the lender's home
# network and `internet` for a public address.
{ pkgs }:
let
  app = ../../gitops/gpu-hub/app;
  python = pkgs.python3;
  image = pkgs.dockerTools.buildImage {
    name = "docker.io/library/probe";
    tag = "1";
    copyToRoot = pkgs.buildEnv {
      name = "root";
      paths = [
        pkgs.busybox
        pkgs.curl
      ];
    };
  };
  # There is no GPU here: drop the one flag that needs it.
  docker = pkgs.writeShellScriptBin "docker" ''
    args=()
    for arg in "$@"; do [[ $arg == --gpus=* ]] || args+=("$arg"); done
    if [[ "$*" == *Runtimes* ]]; then echo nvidia; exit; fi
    exec ${pkgs.docker}/bin/docker "''${args[@]}"
  '';
  nvidia-smi = pkgs.writeShellScriptBin "nvidia-smi" "echo GPU-0000, NVIDIA Test GPU, 12282";
  web = address: {
    networking.firewall.enable = false;
    networking.interfaces.eth1.ipv4.addresses = [
      {
        inherit address;
        prefixLength = 24;
      }
    ];
    systemd.services.web = {
      wantedBy = [ "multi-user.target" ];
      script = ''
        cd ${pkgs.writeTextDir "index.html" "reached\n"}
        ${python}/bin/python -m http.server 80 &
        exec ${python}/bin/python -m http.server 443
      '';
    };
  };
in
pkgs.testers.nixosTest {
  name = "gpu-pool-helper";
  nodes = {
    home = web "192.168.1.3";
    internet = web "203.0.113.9";
    lender =
      { lib, ... }:
      {
        virtualisation = {
          docker.enable = true;
          memorySize = 2048;
          diskSize = 30000;
        };
        networking = {
          interfaces.eth1.ipv4.addresses = lib.mkForce [
            {
              address = "192.168.1.2";
              prefixLength = 24;
            }
            {
              address = "203.0.113.2";
              prefixLength = 24;
            }
          ];
          firewall.enable = false;
        };
        # As on a normal distribution, where the helper finds these in PATH.
        environment.systemPackages = [
          (lib.hiPrio docker)
          nvidia-smi
          python
          pkgs.iptables
        ];
        systemd = {
          services.docker.path = [ pkgs.iptables ];
          tmpfiles.rules = [
            "d /usr/local/bin 0755 root root -"
          ];
          services.hub = {
            wantedBy = [ "multi-user.target" ];
            environment = {
              DATA = "/var/lib/hub";
              PUBLIC_URL = "http://127.0.0.1:8080";
            };
            script = "exec ${python}/bin/python -u ${app}/hub.py serve";
          };
          services.secret-service = {
            wantedBy = [ "multi-user.target" ];
            script = "cd /etc/ssh; exec ${python}/bin/python -m http.server 443";
          };
        };
        security.sudo.wheelNeedsPassword = false;
        users.users.alex = {
          isNormalUser = true;
          extraGroups = [ "wheel" ];
        };
      };
  };
  testScript = ''
    import json

    start_all()
    lender.wait_for_unit("docker.service")
    lender.wait_for_open_port(8080)
    home.wait_for_open_port(443)
    internet.wait_for_open_port(443)
    lender.succeed("docker load < ${image}")
    lender.succeed("install -m755 ${app}/gpu_pool_cli.py /tmp/gpu-pool")

    def join(name):
        link = lender.succeed(
            f"DATA=/var/lib/hub PUBLIC_URL=http://127.0.0.1:8080 "
            f"python3 ${app}/hub.py invite {name}"
        ).strip()
        code = link.split("#join=")[1]
        body = json.dumps({"code": code})
        reply = lender.succeed(
            f"curl -sf -d '{body}' http://127.0.0.1:8080/api/join"
        )
        return json.loads(reply)["key"]

    alex, sam = join("alex"), join("sam")

    def as_alex(command):
        return lender.succeed(f"su - alex -c '{command}'")

    def pool(command):
        return lender.succeed(
            f"GPU_POOL_URL=http://127.0.0.1:8080 GPU_POOL_KEY={sam} "
            f"timeout 180 /tmp/gpu-pool {command} 2>&1 || "
            "{ journalctl -u gpu-pool-helper -u hub --no-pager | tail -40 >&2; exit 1; }"
        )

    def run(script, options=""):
        lender.succeed(f"cat > /tmp/job.sh <<'EOF'\n{script}\nEOF")
        lender.succeed("rm -rf /tmp/job; mkdir /tmp/job; mv /tmp/job.sh /tmp/job/")
        pool("put /tmp/job job")
        out = pool(
            f"run --detach --memory 0.3 --input job {options} docker.io/library/probe:1 -- "
            "sh /work/job/job.sh"
        )
        return out.split()[-1]

    with subtest("lend"):
        # NixOS keeps units read-only; the helper writes a plain one elsewhere.
        lender.succeed(
            "sed -i 's#/etc/systemd/system/#/run/systemd/system/#; "
            "s#\"enable\", \"-q\"#\"is-enabled\", \"-q\"#; "
            "s#is-enabled\", \"-q\", UNIT.name], check=True#is-enabled\", \"-q\", "
            "UNIT.name], check=False#' /tmp/gpu-pool"
        )
        lender.succeed(
            "sed -i 's#Environment=HOME=/root#Environment=HOME=/root "
            "PATH=/run/current-system/sw/bin#' /tmp/gpu-pool"
        )
        as_alex(f"echo {alex} | /tmp/gpu-pool login --url http://127.0.0.1:8080")
        print(as_alex("/tmp/gpu-pool lend --name alex-pc --memory 1"))
        lender.wait_until_succeeds("grep -q ready /var/lib/gpu-pool/current")

    with subtest("a Job reads its input, keeps its results and cannot escape"):
        job = run(
            "id -u; ls /work\n"
            "echo result > $JOB_DIR/out; mkdir $JOB_DIR/d; ln -s /etc $JOB_DIR/etc\n"
            "touch /etc/x 2>/dev/null && echo WROTE-ROOT\n"
            "for target in 192.168.1.3:443 192.168.1.3:80 192.168.1.2:443 "
            "203.0.113.2:443 10.213.77.1:443 10.213.77.1:8080 203.0.113.9:80; do\n"
            "  curl -s -m 3 http://$target && echo REACHED $target\n"
            "done\n"
            "curl -s -m 5 http://203.0.113.9:443\n"
            "exit 0"
        )
        out = pool(f"wait {job}")
        print(out)
        assert "61077" in out and "[done" in out, out
        assert "REACHED" not in out and "WROTE-ROOT" not in out, out
        # Public HTTPS is the one thing that works.
        assert out.count("reached") == 1, out
        pool(f"get jobs/{job} /tmp/results")
        assert lender.succeed("cat /tmp/results/out") == "result\n"
        lender.fail("test -e /tmp/results/etc")

    with subtest("the lender's network is unaffected"):
        lender.succeed("curl -sf -m 3 http://192.168.1.3 http://203.0.113.9")

    with subtest("a pause interrupts, and the Job continues from its save"):
        job = run(
            "n=$(cat $JOB_DIR/n 2>/dev/null || echo 0); echo from $n\n"
            "trap \"exit 0\" TERM\n"
            "while [ $n -lt 15 ]; do n=$((n+1)); echo $n > $JOB_DIR/n; "
            "sleep 1 & wait $!; done; echo end"
        )
        lender.wait_until_succeeds("docker ps | grep gpu-pool")
        lender.sleep(5)
        as_alex("/tmp/gpu-pool pause")
        lender.wait_until_fails("docker ps | grep gpu-pool", timeout=40)
        assert "paused by its owner" in as_alex("/tmp/gpu-pool machine")
        lender.wait_until_succeeds(
            f"GPU_POOL_URL=http://127.0.0.1:8080 GPU_POOL_KEY={sam} "
            f"/tmp/gpu-pool status | grep {job} | grep queued"
        )
        as_alex("/tmp/gpu-pool resume")
        out = pool(f"wait {job}")
        print(out)
        starts = [line for line in out.splitlines() if line.startswith("from")]
        assert len(starts) == 2 and starts[1] != "from 0", out
        assert "end" in out, out

    with subtest("a helper that dies leaves nothing running"):
        job = run("sleep 600")
        lender.wait_until_succeeds("docker ps | grep gpu-pool")
        lender.succeed("systemctl kill -s KILL gpu-pool-helper")
        lender.wait_until_succeeds(
            f"GPU_POOL_URL=http://127.0.0.1:8080 GPU_POOL_KEY={sam} "
            f"/tmp/gpu-pool status | grep {job} | grep restarted || "
            f"docker ps | grep gpu-pool-{job}", timeout=60
        )
        pool(f"cancel {job}")
        lender.wait_until_fails("docker ps | grep gpu-pool", timeout=60)

    with subtest("unlend removes everything"):
        as_alex("/tmp/gpu-pool unlend")
        lender.fail("iptables -S | grep -i gpu")
        lender.fail("test -e /var/lib/gpu-pool -o -e /etc/gpu-pool")
        lender.fail("docker network ls | grep gpu-pool")
  '';
}
