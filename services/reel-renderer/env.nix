# Runtime closure of the reel-renderer image: node 24, pnpm, nixpkgs
# Chromium (hardware WebGL through the GPU node's injected NVIDIA EGL and
# Vulkan drivers), ffmpeg-full (rubberband, libass), sox and fonts. It holds
# no project code; jobs bring their own project directory.
let
  # The fleet's nixpkgs (flake/flake.lock) when the image was introduced; move
  # it deliberately, never with the fleet.
  nixpkgs = builtins.fetchTarball {
    url = "https://github.com/NixOS/nixpkgs/archive/23bf3288d87fd6d46b0f2ef6e7050b770839f5d6.tar.gz";
    sha256 = "0cggrqwjrvj94v1wdg914z9qcs055ikcm8wygdiv11gxyrvbh59p";
  };
  pkgs = import nixpkgs {
    system = "x86_64-linux";
    config = { };
    overlays = [ ];
  };
  fonts = pkgs.makeFontsConf {
    fontDirectories = with pkgs; [
      dejavu_fonts
      liberation_ttf
      noto-fonts
      noto-fonts-color-emoji
    ];
  };
  # Prebuilt glibc binaries in node_modules (Remotion's compositor) expect
  # /lib64/ld-linux-x86-64.so.2; nix-ld answers there, as on the agent VM.
  ldLibraries = pkgs.symlinkJoin {
    name = "reel-ld-libraries";
    paths = with pkgs; [
      stdenv.cc.cc.lib
      zlib
      glibc
    ];
  };
  reelJob = pkgs.writeShellApplication {
    name = "reel-job";
    runtimeInputs = with pkgs; [
      coreutils
      gnutar
      gzip
      jq
    ];
    text = builtins.readFile ./reel-job.sh;
  };
in
pkgs.buildEnv {
  name = "reel-renderer-env";
  paths = with pkgs; [
    reelJob
    nodejs_24
    pnpm
    chromium
    ffmpeg-full
    sox
    bashInteractive
    coreutils
    findutils
    gnugrep
    gnused
    gawk
    gnutar
    gzip
    zstd
    jq
    procps
    which
    cacert
    fontconfig
  ];
  pathsToLink = [
    "/bin"
    "/etc"
    "/share"
  ];
  passthru = {
    inherit fonts ldLibraries;
    nixLd = pkgs.nix-ld;
  };
}
