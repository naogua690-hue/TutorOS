"""Run the API and static frontend on one OS-assigned loopback port."""
import uvicorn

from tutoros.api import create_app


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", "--server.port", dest="port", type=int, default=0)
    uvicorn.run(create_app(), host="127.0.0.1", port=parser.parse_args().port, access_log=False, proxy_headers=False)
