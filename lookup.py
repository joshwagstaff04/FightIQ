import os
import sys
import psycopg2
from dotenv import load_dotenv
from fighter import load_fighters, find

load_dotenv()

conn = psycopg2.connect(os.getenv("DATABASE_URL"))
fighters = load_fighters(conn)
conn.close()

# If name passed as argument, look it up directly
if len(sys.argv) > 1:
    name = " ".join(sys.argv[1:])
    f = find(fighters, name)
    if f:
        print(f.summary())
    else:
        # Fuzzy fallback — show close matches
        name_lower = name.lower()
        matches = [f for f in fighters.values() if name_lower in f.name.lower()]
        if matches:
            print(f'"{name}" not found exactly. Did you mean:')
            for m in matches[:8]:
                print(f"  {m.name}")
        else:
            print(f'No fighter found matching "{name}"')
    sys.exit()

# Interactive mode
print("FightIQ Fighter Lookup — type a name, or 'q' to quit\n")
while True:
    name = input("Fighter: ").strip()
    if name.lower() in ("q", "quit", "exit"):
        break
    if not name:
        continue

    f = find(fighters, name)
    if f:
        print()
        print(f.summary())
    else:
        name_lower = name.lower()
        matches = [f for f in fighters.values() if name_lower in f.name.lower()]
        if matches:
            print(f'  Not found exactly. Close matches:')
            for m in matches[:8]:
                print(f"    {m.name}")
        else:
            print(f'  No fighter found matching "{name}"')
        print()
