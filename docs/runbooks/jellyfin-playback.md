# Jellyfin playback

Check `kubectl -n media logs deploy/jellyfin-subtitles` and
`kubectl -n media logs deploy/jellyfin -c jellyfin` for the same item ID.
A selected track does not imply its WebVTT response has arrived. On a cache
miss Jellyfin can read the whole movie to extract multiple embedded tracks.
The cache lives under `/config/data/data/subtitles` on the local NVMe.

The helper checks the latest 100 movies and 100 episodes every 15 idle
minutes and requests one embedded English text track per source through
Jellyfin. It starts no new background work during playback. An extraction
already running can finish. It uses the existing Seerr API key and has no
filesystem access to media or server configuration.

For Jellyfin Web sessions supporting DisplayMessage it checks selected
embedded text tracks via the internal service every time the selection
changes. A request still pending after five seconds triggers a notice,
then elapsed time every two minutes and a completion or failure notice.
This verifies server availability of captions, not browser rendering.
If the player timed out, reselect the track once ready. Image subtitles
and external files are outside this check.

Check `curl -fsS https://jellyfin.rupan.dev/health` for availability.
Routine [host switches](nixos-host-deployment.md) preserve Jellyfin.
Reboots and Jellyfin upgrades still interrupt the single instance.
Revert the helper commit via GitOps to remove monitoring and prefetching
without restarting Jellyfin or deleting cached tracks.
