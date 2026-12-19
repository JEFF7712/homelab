{
  config,
  lib,
  pkgs,
  fleetInventory,
  ...
}:
let
  cfg = config.homelab.soundbar-eq;
  uid = toString config.users.users.${cfg.user}.uid;
  python = pkgs.python3.withPackages (ps: [ ps.paho-mqtt ]);
  stateDir = "/var/lib/soundbar-eq";

  # Node names and frequencies must match BANDS in soundbar-eq.py. Every band
  # starts flat; the control daemon writes the gains once the node appears.
  band = name: label: freq: q: {
    type = "builtin";
    inherit name label;
    control = {
      Freq = freq;
      Q = q;
      Gain = 0.0;
    };
  };
  # A highshelf at 0 Hz is a flat gain: the daemon's anti-clipping preamp.
  bands = [
    (band "preamp" "bq_highshelf" 0.0 1.0)
    (band "bass" "bq_lowshelf" 80.0 0.707)
    (band "low_mid" "bq_peaking" 250.0 1.0)
    (band "mid" "bq_peaking" 1000.0 1.0)
    (band "presence" "bq_peaking" 3500.0 1.0)
    (band "treble" "bq_highshelf" 10000.0 0.707)
  ];
  links = lib.zipListsWith (from: to: {
    output = "${from.name}:Out";
    input = "${to.name}:In";
  }) (lib.init bands) (lib.tail bands);

  # A standalone filter-chain client (`pipewire -c`), so installing or changing
  # the EQ never restarts the kiosk user's main PipeWire graph.
  filterConf = pkgs.writeText "soundbar-eq-filter.conf" (
    builtins.toJSON {
      "context.properties" = {
        "log.level" = 0;
      };
      "context.spa-libs" = {
        "audio.convert.*" = "audioconvert/libspa-audioconvert";
        "support.*" = "support/libspa-support";
      };
      "context.modules" = [
        {
          name = "libpipewire-module-rt";
          args."nice.level" = -11;
          flags = [
            "ifexists"
            "nofail"
          ];
        }
        { name = "libpipewire-module-protocol-native"; }
        { name = "libpipewire-module-client-node"; }
        { name = "libpipewire-module-adapter"; }
        {
          name = "libpipewire-module-filter-chain";
          args = {
            "node.description" = "Soundbar EQ";
            "media.name" = "Soundbar EQ";
            "filter.graph" = {
              nodes = bands;
              inherit links;
            };
            "audio.channels" = 2;
            "audio.position" = [
              "FL"
              "FR"
            ];
            "capture.props" = {
              "node.name" = "soundbar_eq";
              "media.class" = "Audio/Sink";
              # Above the SPDIF adapter's 3000 so it wins the default sink.
              "priority.session" = 3200;
              "priority.driver" = 3200;
              "session.suspend-timeout-seconds" = 0;
            };
            "playback.props" = {
              "node.name" = "soundbar_eq.output";
              "node.passive" = true;
              "target.object" = cfg.outputNode;
              # Never fall back to the default sink, which is this filter.
              "node.dont-fallback" = true;
              "stream.dont-remix" = true;
            };
          };
        }
      ];
    }
  );
in
{
  options.homelab.soundbar-eq = {
    enable = lib.mkEnableOption "Home Assistant-controlled PipeWire EQ in front of the soundbar";

    user = lib.mkOption {
      type = lib.types.str;
      default = "kiosk";
      description = "System user owning the PipeWire graph the soundbar plays from.";
    };

    outputNode = lib.mkOption {
      type = lib.types.str;
      description = "Exact node.name of the sink feeding the soundbar; the EQ plays into it.";
    };

    mqttHost = lib.mkOption {
      type = lib.types.str;
      default = fleetInventory.hosts.adguard-netbird-01.address;
      description = "MQTT broker host";
    };

    mqttPort = lib.mkOption {
      type = lib.types.port;
      default = 1883;
      description = "MQTT broker port";
    };

    mqttUser = lib.mkOption {
      type = lib.types.str;
      default = "roku-bridge";
      description = "MQTT broker user (its ACL must cover homeassistant/#).";
    };

    passwordFile = lib.mkOption {
      type = lib.types.path;
      description = "Runtime path of the MQTT broker password file, outside the store.";
    };
  };

  config = lib.mkIf cfg.enable {
    # Band gains survive reboots of the ephemeral root.
    environment.persistence."/persist".directories = [
      {
        directory = stateDir;
        user = cfg.user;
        group = config.users.users.${cfg.user}.group;
        mode = "0750";
      }
    ];

    systemd.services.soundbar-eq-filter = {
      description = "Soundbar EQ PipeWire filter-chain";
      after = [ "pipewire.service" ];
      wantedBy = [ "multi-user.target" ];
      environment.XDG_RUNTIME_DIR = "/run/user/${uid}";
      serviceConfig = {
        User = cfg.user;
        ExecStart = "${pkgs.pipewire}/bin/pipewire -c ${filterConf}";
        Restart = "always";
        RestartSec = "3s";
        NoNewPrivileges = true;
      };
    };

    systemd.services.soundbar-eq = {
      description = "Soundbar EQ Home Assistant control (MQTT)";
      after = [
        "network-online.target"
        "soundbar-eq-filter.service"
      ];
      wants = [ "network-online.target" ];
      wantedBy = [ "multi-user.target" ];
      environment.XDG_RUNTIME_DIR = "/run/user/${uid}";
      path = [
        pkgs.pipewire
        pkgs.wireplumber
      ];
      # The password file stays root-owned; systemd hands the service a copy.
      serviceConfig = {
        User = cfg.user;
        LoadCredential = "mqtt-password:${cfg.passwordFile}";
        Restart = "always";
        RestartSec = "5s";
        NoNewPrivileges = true;
      };
      script = ''
        MQTT_PASS="$(< "$CREDENTIALS_DIRECTORY/mqtt-password")"
        export MQTT_PASS
        exec ${python}/bin/python3 -u ${./soundbar-eq.py} \
          --mqtt-host ${lib.escapeShellArg cfg.mqttHost} \
          --mqtt-port ${toString cfg.mqttPort} \
          --mqtt-user ${lib.escapeShellArg cfg.mqttUser} \
          --state-file ${stateDir}/state.json
      '';
    };
  };
}
