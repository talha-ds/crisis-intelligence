"""Crisis Intelligence System v4 — Entry Point"""
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from dotenv import load_dotenv
load_dotenv()

if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    mb   = os.getenv("MAPBOX_TOKEN","")
    mb_ok = mb and mb != "pk.your_mapbox_token_here"
    print(f"""
  ╔═══════════════════════════════════════════════════════╗
  ║      CRISIS INTELLIGENCE SYSTEM  v4.0                ║
  ║      9-Hazard Real-Time Global Monitor                ║
  ╠═══════════════════════════════════════════════════════╣
  ║  Dashboard →  http://localhost:{port}                    ║
  ║  API Docs  →  http://localhost:{port}/docs               ║
  ╠═══════════════════════════════════════════════════════╣
  ║  Mapbox 3D: {"ENABLED" if mb_ok else "FALLBACK (add token to .env)"}
  ╚═══════════════════════════════════════════════════════╝
""")
    uvicorn.run("api.app:app", host="0.0.0.0", port=port, reload=False, log_level="info")
