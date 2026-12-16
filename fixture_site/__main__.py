"""Run the fixture site: python -m fixture_site"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("fixture_site.app:app", host="127.0.0.1", port=8100, log_level="info")
