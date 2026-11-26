# Phase 2 final report

Team members are Yash, Ritesh, Parul and Dhruv. Fill in the session date, private addresses and evidence links from the four-Mac run before submitting. Keep the measured status of each extension.

## Changes from Phase 1

The same four Macs run the original Python backends, private DNS and nginx edge. Phase 2 adds a second resolver on Parul's Mac, a 60-second DNS TTL, temporary PF rules on the backend Macs, and a standby nginx on Dhruv's Mac with its own TLS key. See the [architecture](architecture.md) and the [request flow](request_flow.md). Attach the generated configs, firewall rule exports, client checks and packet evidence from the [setup guide](four_mac_setup.md).

| Test | Evidence to cite | Actual result |
| --- | --- | --- |
| A. Primary DNS outage | 7a–8c. Saved resolver configuration, failed direct query to the primary, query answered by backup, and trusted HTTPS. | Pending live run |
| B. TTL and flush | 11c–11i. Advertised TTL, old peer, peer after expiry, and peer immediately after a cache flush on cutback. | Pending live run |
| C. Backend isolation | 9a–9e. Rule files, edge access, client failure, and access after rollback. | Pending live run |
| D. Backend failover and recovery | 10a–10d. All responses B during outage, then responses from A and B. | Pending live run |
| E. Edge migration | 11a–11i. Matching hostname over verified TLS, fresh client on standby and cached client on the primary. | Pending live run |
| F. Troubleshooting | 12. Describe the injected fault, first failing layer, evidence, repair and successful retest. | Pending faculty evaluation |

## Learning summary

**A. Backup DNS.** Resolver failover keeps the project names available when the primary DNS daemon stops, provided a second resolver is configured and holds the same records. The HTTPS server and the DNS servers can fail independently. Add what the backup query and HTTPS check showed.

**B. DNS TTL.** Clients may reuse a previously returned A record until its TTL expires. A fresh resolver query can therefore return a new address while a warm client still connects to the old one. Add both observed peer addresses, approximate elapsed time, and the flush result.

**C. Service isolation.** The client enters through nginx, and nginx makes a separate TCP connection to the backend port. PF limits that backend path by source address and leaves the HTTPS path intact. Add the before, blocked, allowed and restored results.

**D. Backend failover.** nginx tries another upstream after a connection error and temporarily treats the failed peer as unavailable. After the retry interval, it can try the recovered peer again. Add the observed backend IDs and recovery behavior. The primary edge is still the single HTTPS entry point until a cutover; automatic edge HA would need health monitoring and an independent failover mechanism.

**E. Edge migration.** The same application URL reaches a second TLS endpoint when the resolvers advertise the standby address. The record change does not move already cached clients instantly. Add what the fresh and warm clients observed while both endpoints were available.

**F. Troubleshooting.** The diagnostic separates resolver answers, TCP access, TLS trust and the HTTP/application response. Record the first check that failed during evaluation, what made it fail, and the evidence that it recovered.
