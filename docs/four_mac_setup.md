# Four-Mac setup and demonstration

Use the same updated project folder on each Mac. The launcher controls services on the Mac where you run it. Keep the four Terminal windows open and coordinate the actions in the order below.

| Select | Person | Phase 1 | Added in Phase 2 |
| --- | --- | --- | --- |
| 1 | Yash | Primary DNS and client | DNS TTL and cutover controls |
| 2 | Ritesh | Primary nginx, HTTPS, load balancer and client | Fresh client for the edge cutover |
| 3 | Parul | Backend A | Backup DNS and Backend A firewall |
| 4 | Dhruv | Backend B and client | Standby nginx and Backend B firewall |

## Prepare and start

1. Connect all four Macs to the same private Wi-Fi or LAN. Use a network where the Macs can reach each other. Keep each Mac awake. Yash and Parul need administrator access for DNS, Parul and Dhruv need it for PF, and the client Macs need it to set DNS and trust the certificates.
2. On each Mac, open the active network connection in **System Settings → Network → Details → TCP/IP** and record its current IPv4 address. Use the addresses from the interface connected to the shared LAN.
3. Copy or unzip the updated project on each Mac. Open Terminal in the project folder. For example, if you unzipped it into Downloads:

   ```bash
   cd "$HOME/Downloads/CN-Private-Network"
   bash setup.sh
   ```

4. Select your name. On Yash, use main menu **5** to enter the four current addresses, team name, and HTTPS port. Use **8443** unless your team requires another port. Copy the resulting **network.env** to the same folder on the other three Macs, or enter the same values via **5** on each. The configuration ID printed by the launcher must match. Existing installations should use main menu **4** to restore their old DNS and stop their services before reconfiguring. The [launcher guide](launcher.md) covers software installation and retries.
5. Start main menu **1** in this order: **Parul → Dhruv → Yash → Ritesh**. Move on while Dhruv or Yash is waiting. Ritesh prints the primary certificate fingerprint. Yash and Dhruv paste the fingerprint shown on Ritesh's Mac when asked. Each Mac enters its own administrator password. If a waiting client times out, use **2** after the other services are ready. Use **1** on Ritesh if nginx never started.

Open **6** in the main menu on every Mac. The step numbers below refer to this walkthrough menu. Collect the four local folders under **evidence/collected** at the end. Each step saves its output under the phase, name, step number, and timestamp.

## Phase 1

| Order | Choose on the named Mac | Expected result |
| --- | --- | --- |
| 1 | **Everyone → 1** | LAN inventory and pings. Yash, Ritesh, and Dhruv record DNS through Yash, trusted HTTPS, both backends, and conditional HTTP 304. Ritesh also records direct backend access. |
| 2 | **Dhruv → 2** | Saves a packet capture from the client side of the actual LAN, plus a trusted TLS 1.2 request. Open the capture in Wireshark and mark DNS question/answer, TCP SYN/SYN-ACK/ACK, TLS Certificate and encrypted traffic. Use the [packet evidence guide](full_evidence_guide.md) for filters and TCP sequence/window details. |
| 3 | **Dhruv → 3** | Wrong resolver prevents name-based access while the edge still accepts a direct TCP connection. The action restores DNS and checks trusted HTTPS. |
| 4 | **Yash → 4a**, **Dhruv → 4b**, **Yash → 4c**, **Dhruv → 4d** | DNS returns the wrong destination, and TCP to that destination fails. Yash restores the record and Dhruv verifies recovery. Run 4c even if 4b fails. |
| 5 | **Parul → 5a**, **Dhruv → 5b**, **Dhruv → 5a**, **Dhruv → 5c** | First, Backend B alone serves requests. Then both backends are down, DNS/TLS still work, and the edge returns HTTP 502. |
| 6 | **Parul → 5d**, **Dhruv → 5d**, **Dhruv → 5e**, then **Dhruv → 6** | Both backends recover. A deliberately wrong port fails before TLS, and the correct port still works. |

If inventory/ping fails, verify the recorded interface and the network's client-to-client reachability. The launcher saves the other checks it observed even when the ping check fails.

## Phase 2

| Order | Choose on the named Mac | Expected result |
| --- | --- | --- |
| 7 | **Yash and Parul → 7a**, then **Yash, Ritesh, and Dhruv → 7b** | Both resolvers return the same A records with a 60-second TTL. Clients record both DNS server addresses and confirm HTTPS. |
| 8 | **Yash → 8a**, **Ritesh and Dhruv → 8b**, **Yash → 8c** | Clients reach Parul's DNS while Yash's DNS is paused and still use trusted HTTPS. Restart primary DNS even if the verification fails. |
| 9 | **Parul and Dhruv → 9a**, **Ritesh → 9b**, **Yash → 9c**, **Parul and Dhruv → 9d**, **Yash → 9e** | macOS PF blocks direct backend access from Yash, permits the primary edge, and is rolled back before the standby demo. Step 9a saves the rules and a snapshot of the prior active ruleset. If a backend's active PF ruleset lacks the standard filter anchor, follow the instructor's PF instructions for that Mac. |
| 10 | **Parul → 10a**, **Dhruv → 10b**, **Parul → 10c**, **Dhruv → 10d** | A is stopped, B serves every HTTPS request, and both backends serve again after A restarts. This verifies nginx's passive failover. |
| 11 | Follow the timed cutover below. | Old and fresh clients reach their expected edges. TTL expiry and a manual cache flush both take effect. |
| 12 | **Yash, Ritesh, or Dhruv → 12** during evaluation. | Run the DNS → TCP → TLS → application diagnostic for the faculty's chosen fault. Save the output before and after repair. Explain what each result tells you. |

### Timed cutover

1. **Dhruv → 11a** starts standby nginx, generates its own TLS key pair, and verifies trusted HTTPS. **Ritesh → 11b** verifies Dhruv's fingerprint and installs trust on the second demonstration client. Dhruv can show the fingerprint again via main menu **3**.
2. Get Yash and Parul ready on **11d** before **Dhruv → 11c** warms the DNS cache with the primary address. Once the cache is warm, **Yash and Parul → 11d** promptly, then **Dhruv → 11e** and **Ritesh → 11f**. Run the two client checks in parallel. Dhruv records the old peer and waits for the TTL to expire. Ritesh clears his cache and reaches the standby with a fresh lookup. The URL stays the same.
3. Once 11e and 11f pass, prepare both DNS operators for **11h**. **Dhruv → 11g** warms the cache with the standby address. **Yash and Parul → 11h** promptly, then immediately **Dhruv → 11i**. Dhruv records the old standby peer, flushes the DNS cache, and verifies the primary peer returns straight away.
4. The 60-second countdown starts at each cache-prime step. If you miss it or the Mac did not retain the old answer, do the DNS actions needed to return both resolvers to the old address, repeat the cache prime, and rerun the sequence. Keep both DNS operators at their terminals for any password prompts. During a restart, one resolver can briefly report the old address. The client checks require both to agree before accepting the result.

## Finish and restore

- Collect **evidence/collected/phase1/** and **evidence/collected/phase2/** from all four Macs. Merge the named subfolders. Add marked Wireshark screenshots, complete the [Phase 2 report](phase2_report.md) with your measured results, and use the [architecture](architecture.md) and [request flow](request_flow.md) for the final presentation.
- Return to the main menu via **0**. Use **4** first on **Dhruv and Ritesh**, then **Yash**, then **Parul**. This restores the clients' original DNS before the backup DNS stops, removes any project PF rule on the backend Macs, and stops the local services. Review any error and retry **4** on that Mac. The certificates stay trusted for subsequent sessions. The [Phase 1 reference](../README.md) documents optional certificate removal. Dhruv's standby public certificate is under `shared/trusted/standby.crt` where trusted.
