"""Run ONCE per new electrodes / setup / sample. Prints the IDs the runs need."""
import sys
from getpass import getpass

from portal_client import Portal, PortalError

URL = "https://88-46-189-216.sslip.io"
USER = "your-admin-name"
portal = Portal(URL, user=USER, password=getpass("Password: "))


def add(table, rows):
    """Insert rows and return their new IDs, in the same order."""
    ids = portal.insert_rows(table, rows)["ids"]
    print(table, ids)
    return ids


try:
    working, counter, reference = add("electrodes", [
        {"type": "working", "material": "glassy carbon", "geometry": "disk",
         "area_mm2": 7.07, "diameter_mm": 3.0},
        {"type": "counter", "material": "platinum", "geometry": "wire", "area_mm2": 20},
        {"type": "reference", "material": "Ag/AgCl", "area_mm2": 10},
    ])

    setup = add("setups", [{
        "working_electrode_id": working["electrode_id"],
        "counter_electrode_id": counter["electrode_id"],
        "reference_electrode_id": reference["electrode_id"],
        "electrolyte": "KOH", "electrolyte_concentration": 0.1,
        "electrolyte_conc_unit": "mol/L", "ph": 13.0,
        "temperature_k": 298.15, "atmosphere": "N2",
    }])[0]

    sample = add("samples", [{
        "sample_name": "S001", "synthesis_method": "hydrothermal",
        "synthesis_date": "2026-11-20", "substrate": "carbon cloth",
        "metal": "Fe", "ligand": "bipyridine",
    }])[0]
except PortalError as e:
    sys.exit(f"Stopped: {e}")

print(f"\nPut these in runs.csv: sample_id={sample['sample_id']}, setup_id={setup['setup_id']}")
