# Provenance

Snapshot taken on the OptiPlex on 2026-12-04. SHA-256 of the committed file matches the file that is running. Production data was not copied.

| Repo path | Production path | SHA-256 |
|---|---|---|
| `reference/php/meet_api.php` | `/home/allan/moltbookbr_site/moltbookbr-main/meet_api.php` | `545701baf1335ae9e555ebaae973f3bf15e7a27edb0e27afbc9db9bd9314f7b8` |
| `reference/php/well_known_agent.php` | `/home/allan/moltbookbr_site/moltbookbr-main/well_known_agent.php` | `b01da695d2438a25b046057f30fe113d1d17e0ff5b0ec45a39d4bdcd5b411852` |
| `reference/php/testroom.html` | `/home/allan/moltbookbr_site/moltbookbr-main/testroom.html` | `37b77cefdcfafd064f6e7d60dde8e505bef5b023e17828da4ead3046f6dfeb3c` |
| `reference/nginx/moltbookbr.conf` | `/home/allan/moltbookbr_site/moltbookbr_nginx.conf` | `2395c98d7058ff753bc1ae1eb7e5f0332ddfca080b66202eb0118712b13b9640` |
| `reference/nginx/skyline-rate-limits.conf` | `/etc/nginx/conf.d/skyline-rate-limits.conf` | `7e7a0485b3e97cdbacb8e67fea719f2918281116f7b5ce41e9dd670e9bd2b9a0` |
| `reference/corp/app.py` | `/home/allan/skyline_corp/app.py` | `0c80087115e4c805071725fe3e63d53e8f736346488a6a12b5c77c86061409c4` |
| `reference/mission-control/app.py` | `/home/allan/skyline_mission_control/app.py` | `904ddc728c781ce1aac33670cfdfb772ba5240ba8d8f5eefab527ed90cc03bef` |

Left on the host, on purpose:

- `skyline_data/tokens.json`, `meet_data.json`, `access.log`, `emails.txt`
- `skyline_corp/data/pilots.db`, `skyline_corp/app.log`
- `skyline_mission_control/backlog.db`, `app.log`, htpasswd
- backups (`*.v1-bkp`, `*.v2-bkp`)
- `scripts/monitor_agent_register.py` (reads the live token file and has personal phone numbers)

Two docs were edited after the copy, so they are not byte-identical to the host: `reference/corp/README.md` and `reference/mission-control/RUNBOOK.md`. The Cloudflare tunnel id was replaced with a placeholder. The PHP, nginx, and `app.py` files were not edited.

