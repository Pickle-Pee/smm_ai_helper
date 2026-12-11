"""Route scoped Docker syslog messages to age-bounded journald namespaces."""

import re
import socket
import time


AUDIT = re.compile(
    rb"(?:INFO:brenvio\.security:|"
    rb"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2},[0-9]{3} \[INFO\] brenvio\.security "
    rb"request_id=(?:[a-f0-9]{32}|-) user_id=(?:[0-9]{1,19}|-) "
    rb"agent_type=- expert_core_version=- tokens=- image_mode=-: )"
    rb"(security_event event=[a-z_]+ outcome=(?:success|failure) http_status=[1-5][0-9]{2})"
)
BACKEND = re.compile(rb"\bbrenvio-backend(?:\[[0-9]+\])?: (?P<message>[^\n]*)(?:\n)?$")


def send(connection, target, packet):
    for attempt in range(3):
        try:
            connection.sendto(packet, f"/run/systemd/journal.{target}/dev-log")
            return
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.1)


def main():
    with socket.socket(fileno=3) as incoming, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as output:
        while True:
            packet = incoming.recv(65536)
            if not packet:
                continue
            entry = BACKEND.search(packet)
            audit = AUDIT.fullmatch(entry["message"]) if entry else None
            try:
                if audit:
                    send(output, "brenvio-security", b"<30>brenvio-security: " + audit[1])
                else:
                    send(output, "brenvio-operations", packet)
            except OSError:
                # The relay must not duplicate application data into the host journal.
                print("Brenvio log destination unavailable", flush=True)


if __name__ == "__main__":
    main()
