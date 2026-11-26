"""Role-specific course walkthrough and evidence checks."""
import datetime
import os
import re
import shlex
import signal
import subprocess
import sys
import time

import backend_firewall
import client_dns
from env_loader import ROOT
from render_config import DNS_TTL, SERVICE_PATHS, render, write_atomic


def lan_interface(ip):
    matches = []
    for service in client_dns.services():
        result = subprocess.run(["/usr/sbin/ipconfig", "getifaddr", service["device"]], capture_output=True, text=True)
        if result.stdout.strip() == ip:
            matches.append(service["device"])
    if len(set(matches)) != 1:
        raise ValueError(f"Cannot identify the LAN interface for {ip}. Check the Wi-Fi and current network.env.")
    return matches[0]


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Walkthrough:
    def __init__(self, role, env, launcher):
        self.role = role
        self.env = env
        self.launcher = launcher
        self.edge = env["EDGE_IP"]
        self.standby_ip = env["MAC4_IP"]
        self.app = env["APP_DOMAIN"]
        self.api = env["API_DOMAIN"]
        self.port = env["HTTPS_PORT"]
        self.resolvers = (env["DNS_IP"], env["MAC3_IP"])
        self.role_ip = env[f"MAC{role}_IP"]

    def note(self, value):
        print(value, flush=True)
        with (self.evidence / "output.txt").open("a") as output:
            print(value, file=output)

    def command(self, args, check=True, timeout=70):
        args = list(map(str, args))
        self.note(f"$ {shlex.join(args)}")
        environment = {key: value for key, value in os.environ.items()
                       if key not in ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR")}
        result = subprocess.run(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", timeout=timeout, env=environment)
        if result.stdout:
            self.note(result.stdout.rstrip())
        require(not check or result.returncode == 0, f"Command exited {result.returncode}. See the output above.")
        return result

    def script(self, path, *args, **options):
        return self.command(["/bin/bash", ROOT / path, *args], **options)

    def dns_settings(self, *args):
        self.command([sys.executable, ROOT / "shared/client_dns.py", *args])

    def service(self, name, action):
        args = ["--background"] if action == "start" else []
        self.command([sys.executable, ROOT / "shared/service_control.py", name, action, *args])

    def runtime(self, name):
        return ROOT / SERVICE_PATHS[name][0] / "runtime"

    def export(self, name):
        _, binary = SERVICE_PATHS[name]
        path = self.runtime(name) / f"{binary}.conf"
        (self.evidence / path.name).write_text(path.read_text())
        certificate = path.parent.parent / "certs/server.crt"
        if certificate.is_file():
            (self.evidence / "server.crt").write_text(certificate.read_text())

    def dig(self, name, server=None, check=True, tries=1):
        target = ["@" + server] if server else []
        return self.command(["/usr/bin/dig", *target, "+time=2", f"+tries={tries}",
                             "+noall", "+answer", "+comments", "+stats", name, "A"], check=check)

    def answer(self, result, name):
        pattern = rf"^{re.escape(name)}\.\s+(\d+)\s+IN\s+A\s+(\S+)"
        return [(ip, int(ttl)) for ttl, ip in re.findall(pattern, result.stdout, re.M)]

    def assert_dns(self, server, name, destination, ttl=None):
        result = self.dig(name, server)
        answer = self.answer(result, name)
        require(f"SERVER: {server}#53" in result.stdout and len(answer) == 1
                and answer[0][0] == destination and (ttl is None or ttl == answer[0][1]),
                f"{server} did not advertise {name} at {destination}" + (f" with TTL {ttl}." if ttl else "."))

    def flush_dns(self):
        self.command(["sudo", "/usr/bin/dscacheutil", "-flushcache"])
        self.command(["sudo", "/usr/bin/killall", "-HUP", "mDNSResponder"])

    def curl(self, *, name=None, port=None, pinned=None, extra=(), check=True):
        name = name or self.app
        port = port or self.port
        resolve = ["--resolve", f"{name}:{port}:{pinned}"] if pinned else []
        return self.command(["/usr/bin/curl", "--disable", "--noproxy", "*", "--ipv4", "--http1.1",
                             "--silent", "--show-error", "--connect-timeout", "10", "--max-time", "20",
                             "-i", "-w", "\nHTTP=%{http_code} PEER=%{remote_ip}\n",
                             *resolve, *extra, f"https://{name}:{port}/api/status"], check=check)

    def endpoint(self, response, code=200):
        match = re.search(rf"^HTTP={code} PEER=(\S+)$", response.stdout, re.M)
        require(match, f"Expected HTTPS status {code} with an identifiable peer.")
        return match[1]

    def tcp(self, ip, port, check=True):
        return self.command(["/usr/bin/nc", "-vz", "-G", "3", ip, port], check=check)

    def baseline(self):
        interface = lan_interface(self.role_ip)
        self.script("shared/record_inventory.sh", self.role, interface)
        inventory = ROOT / "evidence/collected" / f"mac{self.role}-inventory.txt"
        (self.evidence / "inventory.txt").write_text(inventory.read_text())
        pings = self.script("shared/ping_all.sh", check=False)
        if self.role in (1, 2, 4):
            self.script("shared/verify_phase1.sh", timeout=120)
        if self.role == 2:
            self.script("shared/test_backends.sh")
            self.export("nginx")
        if self.role == 1:
            self.export("dns")
        if self.role == 3:
            self.script("mac3_backend_a/verify.sh")
        require(not pings.returncode, "Some LAN pings failed. The other results were saved. Check peer reachability and repeat.")

    def capture(self):
        interface = lan_interface(self.role_ip)
        self.command(["sudo", "-v"])
        capture = self.evidence / "phase1.pcap"
        capture_log = self.evidence / "tcpdump.txt"
        expression = (f"host {self.role_ip} and ("
                      f"(host {self.resolvers[0]} and port 53) or (host {self.edge} and tcp port {self.port}))")
        args = ["sudo", "-n", "/usr/sbin/tcpdump", "-U", "-n", "-s", "0", "-i", interface, "-w", "-", expression]
        self.note(f"$ {shlex.join(args)} > {capture}")
        with capture.open("wb") as stream, capture_log.open("w") as errors:
            process = subprocess.Popen(args, stdout=stream, stderr=errors, cwd=ROOT)
            try:
                for _ in range(50):
                    if process.poll() is not None or "listening on" in capture_log.read_text():
                        break
                    time.sleep(0.1)
                require(process.poll() is None and "listening on" in capture_log.read_text(),
                        f"Packet capture did not start. See {capture_log}.")
                self.dig(self.app, self.resolvers[0])
                self.endpoint(self.curl(extra=("--tls-max", "1.2", "-v")))
            finally:
                if process.poll() is None:
                    try:
                        process.send_signal(signal.SIGINT)
                    except PermissionError:
                        # tcpdump runs under sudo. Ask sudo to interrupt only this invocation.
                        self.command(["sudo", "-n", "/bin/kill", "-INT", process.pid], check=False)
                process.wait(timeout=10)
        self.command(["/usr/sbin/tcpdump", "-nn", "-r", capture, "-c", "12"])
        require(capture.stat().st_size > 24, "Capture has no packets.")
        dns = self.command(["/usr/sbin/tcpdump", "-nn", "-r", capture, "port 53"])
        require(self.app in dns.stdout and f"A {self.edge}" in dns.stdout,
                "Capture does not show both the project DNS question and answer.")
        tcp = self.command(["/usr/sbin/tcpdump", "-nn", "-r", capture, "tcp"])
        require("Flags [S" in tcp.stdout and "Flags [S." in tcp.stdout, "Capture does not show the edge TCP handshake.")
        self.note("Open phase1.pcap in Wireshark. Mark the DNS query and answer, TCP SYN/SYN-ACK/ACK, and TLS handshake.")

    def wrong_resolver(self):
        try:
            self.dns_settings("wrong-server")
            failed = self.dig(self.app, check=False)
            require(not self.answer(failed, self.app), "A DNS answer was returned. Stop Phase 2 backup DNS before this Phase 1 check.")
            self.tcp(self.edge, self.port)
            result = self.curl(check=False)
            require(result.returncode == 6, "Expected curl name resolution failure. Check active and cached DNS settings.")
        finally:
            self.dns_settings("repair-project")
            self.endpoint(self.curl())

    def wrong_record(self):
        self.service("dns", "stop")
        try:
            self.command([sys.executable, ROOT / "shared/failure_injection.py", "wrong-record"])
            self.service("dns", "start")
        except (Exception, KeyboardInterrupt):
            self.phase1_dns()
            raise
        self.export("dns")

    def observe_wrong_record(self):
        self.flush_dns()
        wrong = self.env["MAC3_IP"]
        self.assert_dns(self.resolvers[0], self.app, wrong)
        require(self.answer(self.dig(self.app), self.app) == [(wrong, 0)], "Client did not get the wrong record.")
        require(self.tcp(wrong, self.port, check=False).returncode != 0, "The wrong destination unexpectedly has an HTTPS listener.")
        require(self.curl(check=False).returncode in (7, 28), "Expected the wrong IP to cause a connection failure.")

    def phase1_dns(self):
        self.service("dns", "stop")
        self.script("mac1_dns_client/start_dns.sh", "--background")
        self.assert_dns(self.resolvers[0], self.app, self.edge)
        self.export("dns")

    def good_https(self):
        self.flush_dns()
        require(self.endpoint(self.curl()) == self.edge, "Expected the primary edge after restoring DNS.")

    def stop_backend(self):
        role = "mac3_backend_a" if self.role == 3 else "mac4_backend_b_client"
        self.script(f"{role}/stop_backend.sh")

    def start_backend(self):
        self.launcher.start_backend(self.role, self.env)
        check = "backend-a" if self.role == 3 else "backend-b"
        self.command([sys.executable, ROOT / "shared/checks.py", check])

    def only_b(self):
        for _ in range(6):
            response = self.curl()
            self.endpoint(response)
            require(re.search(r"^X-Backend:\s*B\s*$", response.stdout, re.I | re.M), "Expected Backend B on every request.")

    def both_down(self):
        self.assert_dns(self.resolvers[0], self.app, self.edge)
        self.endpoint(self.curl(extra=("-v",)), code=502)

    def both_up(self):
        # Allow nginx's default passive retry interval to expire after A/B restart.
        self.note("Waiting 11 seconds for nginx to retry the restored backends.")
        time.sleep(11)
        self.script("shared/test_load_balancing.sh")

    def wrong_port(self):
        port = "65534" if self.port != "65534" else "65533"
        self.assert_dns(self.resolvers[0], self.app, self.edge)
        require(self.tcp(self.edge, port, check=False).returncode != 0, f"{port} is open on the edge. Ask the edge operator to free it before repeating.")
        require(self.curl(port=port, check=False).returncode in (7, 28), "Expected the wrong port to fail before TLS.")
        self.endpoint(self.curl())

    def dns_service(self):
        return "dns" if self.role == 1 else "backup-dns"

    def start_phase2_dns(self):
        self.launcher.dependencies(self.role, phase2=True)
        service = self.dns_service()
        self.service(service, "stop")
        try:
            render(service, phase2=True)
            self.service(service, "start")
        except (Exception, KeyboardInterrupt):
            if self.role == 1:
                self.phase1_dns()
            raise
        self.assert_dns(self.role_ip, self.app, self.edge, DNS_TTL)
        self.assert_dns(self.role_ip, self.api, self.edge, DNS_TTL)
        self.export(service)

    def dual_resolvers(self):
        for server in self.resolvers:
            self.assert_dns(server, self.app, self.edge, DNS_TTL)
            self.assert_dns(server, self.api, self.edge, DNS_TTL)
        self.launcher.set_dns(self.role, self.env, backup=True)
        self.command(["/usr/sbin/scutil", "--dns"])
        self.endpoint(self.curl())

    def pause_primary(self):
        self.assert_dns(self.resolvers[1], self.app, self.edge, DNS_TTL)
        self.assert_dns(self.resolvers[1], self.api, self.edge, DNS_TTL)
        self.service("dns", "stop")

    def backup_check(self):
        self.flush_dns()
        for name in (self.app, self.api):
            self.assert_dns(self.resolvers[1], name, self.edge, DNS_TTL)
            unreachable = self.dig(name, self.resolvers[0], check=False)
            require(unreachable.returncode != 0, "Primary DNS still replies. Make sure Yash paused it.")
            result = self.dig(name, tries=2)
            require(f"SERVER: {self.resolvers[1]}#53" in result.stdout
                    and self.answer(result, name) == [(self.edge, DNS_TTL)], "The configured resolver did not fail over to Parul.")
        self.endpoint(self.curl(name=self.api))

    def firewall_on(self):
        interface = lan_interface(self.role_ip)
        backend_firewall.enable(self.role, self.env, interface, self.evidence, self.command)

    def firewall_off(self):
        require(backend_firewall.state_path(self.role).exists(), "No project PF session is active on this backend.")
        backend_firewall.restore(self.role, self.command)

    def firewall_allowed(self):
        self.script("shared/test_backends.sh")
        self.endpoint(self.curl())

    def firewall_denied(self):
        for letter in ("A", "B"):
            result = self.tcp(self.env[f"BACKEND_{letter}_IP"], self.env[f"BACKEND_{letter}_PORT"], check=False)
            require(result.returncode != 0, f"Backend {letter} still accepts direct connections from this client.")
        self.endpoint(self.curl())

    def start_standby(self):
        self.launcher.dependencies(self.role, phase2=True)
        self.command([sys.executable, ROOT / "shared/certificate.py", "--standby"])
        self.service("standby", "stop")
        render("standby")
        self.service("standby", "start")
        self.export("standby")
        self.trust_standby()

    def trust_standby(self):
        self.launcher.trust_for_client(self.role, {**self.env, "EDGE_IP": self.standby_ip}, standby=True)
        require(self.endpoint(self.curl(pinned=self.standby_ip)) == self.standby_ip,
                "Standby validation must reach Dhruv.")

    def switch_dns(self, destination):
        service = self.dns_service()
        config = self.runtime(service) / "dnsmasq.conf"
        require(config.is_file(), "Start Phase 2 DNS on this Mac first.")
        original = config.read_text()
        require(f"local-ttl={DNS_TTL}\n" in original, "Start Phase 2 DNS on this Mac first.")
        updated, count = re.subn(rf"^host-record={re.escape(self.app)},[0-9.]+$",
                                f"host-record={self.app},{destination}", original, flags=re.M)
        require(count == 1, "Expected exactly one application record in dnsmasq.conf.")
        self.service(service, "stop")
        try:
            write_atomic(config, updated)
            self.service(service, "start")
            self.assert_dns(self.role_ip, self.app, destination, DNS_TTL)
            self.assert_dns(self.role_ip, self.api, self.edge, DNS_TTL)
        except (Exception, KeyboardInterrupt):
            self.service(service, "stop")
            write_atomic(config, original)
            self.service(service, "start")
            raise
        self.export(service)

    def cache_file(self):
        return ROOT / "shared/runtime/dns-ttl-demo.txt"

    def warm_cache(self, expected):
        for server in self.resolvers:
            self.assert_dns(server, self.app, expected, DNS_TTL)
        self.flush_dns()
        peer = self.endpoint(self.curl())
        require(peer == expected, f"Expected to cache {expected}, connected to {peer}.")
        path = self.cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, f"{self.app} {peer} {time.time()}\n")
        self.note(f"Cache primed for {DNS_TTL} seconds. Tell Yash and Parul to switch records now.")

    def cache_moved(self, previous, destination, flush=False):
        path = self.cache_file()
        require(path.is_file(), "Prime this Mac's DNS cache before changing the record.")
        name, warmed_ip, when = path.read_text().split()
        require(name == self.app and warmed_ip == previous, "Prime the expected old DNS answer first.")
        for server in self.resolvers:
            self.assert_dns(server, self.app, destination, DNS_TTL)
        deadline = float(when) + DNS_TTL
        require(time.time() < deadline, "The cache window expired before observation. Reset both records and repeat with the DNS operators ready.")
        peer = self.endpoint(self.curl())
        require(peer == previous, f"The macOS client did not retain {previous}. Re-prime, switch both DNS servers promptly, and repeat.")
        self.note(f"Existing client still reaches {previous}; both DNS servers now advertise {destination}.")
        if flush:
            self.flush_dns()
        else:
            self.note("Waiting for the original DNS TTL to expire.")
            time.sleep(max(0, deadline - time.time()) + 3)
        require(self.endpoint(self.curl()) == destination, f"The client did not move to {destination} after {'flush' if flush else 'expiry'}.")
        path.unlink()

    def fresh_standby(self):
        for server in self.resolvers:
            self.assert_dns(server, self.app, self.standby_ip, DNS_TTL)
        self.flush_dns()
        require(self.endpoint(self.curl()) == self.standby_ip, "Expected the fresh lookup to connect to Dhruv’s edge.")

    def diagnose(self):
        result = self.dig(self.app, check=False)
        answer = self.answer(result, self.app)
        require(len(answer) == 1, "DNS layer failed. Compare client DNS with direct queries to Yash and Parul.")
        ip, ttl = answer[0]
        self.note(f"DNS returned {ip} with TTL {ttl}. Check that this is the intended active edge.")
        require(ip in (self.edge, self.standby_ip), "DNS returned an address outside the edge pair. Inspect the records.")
        require(not self.tcp(ip, self.port, check=False).returncode, "TCP layer failed. Check routes, port, firewall, and listener.")
        result = self.curl(pinned=ip, extra=("-v",), check=False)
        require(not result.returncode, "TCP connected but HTTPS failed. Inspect curl's TLS or connection error and verify the certificate.")
        self.endpoint(result)
        require(re.search(r"^X-Backend:\s*[AB]\s*$", result.stdout, re.I | re.M),
                "HTTPS worked but the application/backend response is wrong.")
        self.note("DNS, TCP, certificate validation, and the application response passed. Repeat after the evaluator's repair.")


def menu(role, env, launcher):
    demo = Walkthrough(role, env, launcher)
    all_macs = (1, 2, 3, 4)
    clients = (1, 2, 4)
    backends = (3, 4)
    phase1 = {
        "1": (all_macs, "Save inventory, ping and Phase 1 checks", demo.baseline),
        "2": ((4,), "Capture Phase 1 DNS, TCP and TLS traffic", demo.capture),
        "3": ((4,), "Wrong client DNS server, check and restore", demo.wrong_resolver),
        "4a": ((1,), "Publish wrong app DNS record", demo.wrong_record),
        "4b": ((4,), "Verify wrong DNS record and failed connection", demo.observe_wrong_record),
        "4c": ((1,), "Restore Phase 1 DNS record", demo.phase1_dns),
        "4d": ((4,), "Verify correct HTTPS after DNS restoration", demo.good_https),
        "5a": (backends, "Stop this Mac's backend", demo.stop_backend),
        "5b": ((4,), "Verify Backend B serves every request", demo.only_b),
        "5c": ((4,), "Verify both backends stopped and edge returns 502", demo.both_down),
        "5d": (backends, "Restart this Mac's backend", demo.start_backend),
        "5e": ((4,), "Verify both backends after recovery", demo.both_up),
        "6": ((4,), "Wrong HTTPS port, then correct port", demo.wrong_port),
    }
    phase2 = {
        "7a": ((1, 3), "Start this Mac's Phase 2 DNS with 60-second TTL", demo.start_phase2_dns),
        "7b": (clients, "Configure and verify primary plus backup DNS on this client", demo.dual_resolvers),
        "8a": ((1,), "Pause primary DNS while backup remains live", demo.pause_primary),
        "8b": ((2, 4), "Verify configured backup DNS and trusted HTTPS", demo.backup_check),
        "8c": ((1,), "Restart primary DNS and verify its records", demo.start_phase2_dns),
        "9a": (backends, "Apply this backend's temporary PF rule", demo.firewall_on),
        "9b": ((2,), "Prove the primary edge can reach both backend ports", demo.firewall_allowed),
        "9c": ((1,), "Prove direct backend access is blocked and HTTPS works", demo.firewall_denied),
        "9d": (backends, "Remove this backend's project PF rule", demo.firewall_off),
        "9e": ((1,), "Verify both backend ports are reachable after rollback", demo.firewall_allowed),
        "10a": ((3,), "Stop Backend A for the failover demo", demo.stop_backend),
        "10b": ((4,), "Verify all requests still succeed and use Backend B", demo.only_b),
        "10c": ((3,), "Restart Backend A", demo.start_backend),
        "10d": ((4,), "Verify both backends serve after recovery", demo.both_up),
        "11a": ((4,), "Start standby nginx, print fingerprint and verify trusted HTTPS", demo.start_standby),
        "11b": ((2,), "Trust Dhruv's standby certificate and verify it", demo.trust_standby),
        "11c": ((4,), "Prime the cache with the current primary edge", lambda: demo.warm_cache(demo.edge)),
        "11d": ((1, 3), "Point app DNS at the standby edge", lambda: demo.switch_dns(demo.standby_ip)),
        "11e": ((4,), "Verify cached primary followed by standby after TTL expiry", lambda: demo.cache_moved(demo.edge, demo.standby_ip)),
        "11f": ((2,), "Verify fresh lookup reaches the standby edge", demo.fresh_standby),
        "11g": ((4,), "Prime the cache with the standby edge before cutback", lambda: demo.warm_cache(demo.standby_ip)),
        "11h": ((1, 3), "Restore app DNS to the primary edge", lambda: demo.switch_dns(demo.edge)),
        "11i": ((4,), "Verify cached standby, flush DNS and verify immediate cutback", lambda: demo.cache_moved(demo.standby_ip, demo.edge, flush=True)),
        "12": (clients, "Diagnose the evaluator's fault from DNS through the app", demo.diagnose),
    }
    available = {key: step for key, step in {**phase1, **phase2}.items() if role in step[0]}
    guide = ROOT / "docs/four_mac_setup.md"
    print(f"\nRun the actions in the team order in {guide}. Wait for each named Mac before advancing.")
    while True:
        for label, group in (("Phase 1", phase1), ("Phase 2", phase2)):
            print(f"\n{label} — {launcher.PEOPLE[role]}")
            for key, (_, title, _) in group.items():
                if key in available:
                    print(f"  {key}. {title}")
        print("  0. Return to the main menu")
        choice = launcher.prompt("Enter the next step from the guide").lower()
        if choice == "0":
            return
        if choice not in available:
            print("Choose one of the steps shown for your Mac.")
            continue
        _, title, action = available[choice]
        phase = "phase1" if choice in phase1 else "phase2"
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        demo.evidence = ROOT / "evidence/collected" / phase / launcher.PEOPLE[role] / f"{choice}-{stamp}"
        demo.evidence.mkdir(parents=True)
        demo.note(f"{stamp} | {launcher.PEOPLE[role]} | {title}")
        try:
            action()
        except (ValueError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            demo.note(f"CHECK NEEDS ATTENTION: {exc or 'interrupted'}")
            print(f"Evidence so far saved in {demo.evidence}")
            continue
        demo.note("PASS")
        print(f"Evidence saved in {demo.evidence}")
