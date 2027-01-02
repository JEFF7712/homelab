# Rupan's agent VMs are full development environments: Forgejo Git and API, the
# signed niks3 cache, Woodpecker and approvals, and SSH to every fleet host, as
# `just doctor --live` and `just ship` require. The Kubernetes API is granted by
# each workspace's kubernetes_api.
fleetInventory:
[
  {
    address = fleetInventory.hosts.nas-01.address;
    ports = [
      22
      2222
      3000
      8090
    ];
  }
  {
    address = fleetInventory.hosts.homelab-04.address;
    ports = [
      22
      8000
      8020
    ];
  }
  {
    address =
      (builtins.head (
        builtins.filter (record: record.name == "OPNsense.internal") fleetInventory.dns.records
      )).address;
    ports = [ 443 ];
  }
  {
    # home-pc-01-ssh and homelab-06-ssh relays: read-only agent-observer access
    # to the remote hosts (docs/runbooks/home-pc-01.md, homelab-06.md), and
    # vm3-ssh: the agent VM on homelab-06.
    address = fleetInventory.hosts.adguard-netbird-01.address;
    ports = [
      2201
      2204
      2205
    ];
  }
  {
    # Sam's gaming PC, wired then Wi-Fi: the `homelab` account that sets it
    # up as a GPU pool node. Reservations and the router rule are in
    # tofu/opnsense/inventory.nix.
    address = "10.0.20.135";
    ports = [ 22 ];
  }
  {
    address = "10.0.20.210";
    ports = [ 22 ];
  }
]
++
  map
    (name: {
      address = fleetInventory.hosts.${name}.address;
      ports = [ 22 ];
    })
    (
      builtins.filter (name: name != "nas-01" && name != "homelab-04") (
        builtins.attrNames fleetInventory.hosts
      )
    )
