{ pkgs, ... }:
let
  installerZip = pkgs.fetchurl {
    url = "https://www.x-plane.com/update/installers11/X-Plane11InstallerLinux.zip";
    hash = "sha256-b5AijqVZzQiYVoLxNYZWwrqcza1dUDUC7mh79hpqlbA=";
  };
  installer = pkgs.runCommand "x-plane-11-installer" { } ''
    ${pkgs.unzip}/bin/unzip -p ${installerZip} 'X-Plane 11 Installer Linux' > "$out"
    chmod +x "$out"
  '';

  # GTK 2 is retired in nixpkgs. Keep the Debian runtime private to X-Plane.
  gtkDeb = pkgs.fetchurl {
    url = "https://deb.debian.org/debian/pool/main/g/gtk+2.0/libgtk2.0-0t64_2.24.33-7_amd64.deb";
    hash = "sha256-0y29AyepEy7IldNQpwhSaIqfSB8XM6LPTvQGQhgdros=";
  };
  gtkRuntime = pkgs.runCommand "x-plane-gtk2" { } ''
    ${pkgs.libarchive}/bin/bsdtar -xf ${gtkDeb} data.tar.xz
    tar -xf data.tar.xz
    mkdir -p "$out/lib"
    cp -a usr/lib/x86_64-linux-gnu/lib{gtk,gdk}-x11-2.0.so.* "$out/lib/"
  '';
  runtime =
    (pkgs.steam.override {
      extraPkgs = p: [
        gtkRuntime
        p.libGLU
        p.libxinerama
        p.libxcomposite
        p.libxdamage
        p.openal
        p.at-spi2-core
        p.curl
      ];
    }).run;
  launcher = pkgs.writeShellScriptBin "x-plane-11" ''
    set -eu
    run=${runtime}/bin/steam-run
    if [[ ''${1:-} == --check ]]; then
      exec "$run" /lib64/ld-linux-x86-64.so.2 --list ${installer}
    fi
    if [[ -f "$HOME/.local/share/Steam/steamapps/appmanifest_269950.acf" ]]; then
      exec steam -applaunch 269950
    fi
    launch() {
      if [[ -x "$1/X-Plane-x86_64" ]]; then
        cd -- "$1"
        exec "$run" ./X-Plane-x86_64
      fi
    }
    registry="$HOME/.x-plane/x-plane_install_11.txt"
    if [[ -r "$registry" ]]; then
      while IFS= read -r dir || [[ -n "$dir" ]]; do
        [[ "$dir" == /* ]] && launch "$dir"
      done < "$registry"
    fi
    launch "$HOME/Desktop/X-Plane 11"
    launch "$HOME/X-Plane 11"
    cd "$HOME"
    exec "$run" ${installer}
  '';
in
{
  environment.systemPackages = [
    launcher
    (pkgs.makeDesktopItem {
      name = "x-plane-11";
      desktopName = "X-Plane 11";
      exec = "${launcher}/bin/x-plane-11";
      icon = "applications-games";
      categories = [
        "Game"
        "Simulation"
      ];
    })
  ];
}
