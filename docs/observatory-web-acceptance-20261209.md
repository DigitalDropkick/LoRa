# MeshDeck Observatory web acceptance

On December 9, 2026 (Acer local time), the dedicated web checkout on ser3d served product `c7657a5` through Tailscale HTTPS. The pre-existing dirty checkout was captured in Acer commit `afe4de5` before edits. Product changes are `964072e`, `37c088f`, and `c7657a5`. The branch is `feat/observatory-field-planning-20261209`. The recovery procedure lives in [the web guide](meshdeck-web.md#rollback-for-the-december-9-web-update).

| Boundary | Result |
| --- | --- |
| Python suite on Acer | 346 passed; one existing Starlette test-client dependency deprecation warning. |
| Synthetic browser | Chromium exercised all eight views on desktop, phone and tablet viewports. The repeatable check opened node details, navigated to tests, toggled overlays, placed map points, compared two sites, and verified retry after an injected 503. A synthetic ridge and missing terrain are covered by separate numerical tests. |
| Private HTTPS on ser3d | Chromium loaded all eight views at all three sizes. A desktop two-site comparison produced four clearance assessments and four sampled elevation profiles. Phone and tablet layouts independently rendered the live network, station, power and planning reports. |
| Second browser engine | Linux WebKit with a tablet viewport loaded Overview, Planning, point selection and cancellation, archived map tiles, Stations and Power. This was browser-engine validation on Acer. |
| Browser export | The four JSON/CSV downloads from Tests and Power were checked using default privacy selections. Each JSON parsed and both CSVs contained headers. Browser requests were restricted to reads. |
| Rollback and isolation | The deployer verified all original file hashes, rehearsed both restoration steps in a disposable checkout, and independently matched the 11 deployed product files to Git on ser3d. Both radio-service process IDs survived the web-only restarts. The DD Pocket sync timer stayed active. |

The existing site and gap archive had no saved candidates or qualifying gaps at review time. Coverage without a visit remains unknown. The two test points sampled during acceptance were temporary map inputs. A controlled two-way radio test at a proposed installation site remains the way to validate a real link. Physical handset and iPad behavior were not independently exercised.

Under the live browser sequence the web service reached its existing 256 MiB memory limit. The cgroup recorded no OOM kill or automatic restart during acceptance. The profile cache and simultaneous request count are bounded; concurrent multi-user load and long-duration memory behavior remain uncharacterized. The memory limit remains relevant to latency during heavier use.

Source changes cover `web.py`, `web_data.py`, `terrain.py`, the shared report loader, planner, page layout, map layers, power reports and route navigation. Reproduction commands are in [the web guide](meshdeck-web.md#browser-acceptance). Operational screenshots and browser logs remain private on the Acer under `~/.local/share/meshdeck-review/20261209/`.
