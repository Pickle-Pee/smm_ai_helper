"""Check the package inventory of the final linux/amd64 image, including base packages."""
from importlib.metadata import distributions
from pathlib import Path

for package in sorted(f"{p.name}=={p.version}" for p in distributions()):
    print("python", package)
rows = []
for record in Path("/lib/apk/db/installed").read_text().strip().split("\n\n"):
    fields = dict(line.split(":", 1) for line in record.splitlines() if line.startswith(("C:", "P:", "V:")))
    rows.append(f"apk {fields['P']}={fields['V']} {fields['C']}")
print(*sorted(rows), sep="\n")
