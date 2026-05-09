import argparse
import json
import httpx

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", required=True)
    args = parser.parse_args()

    resp = httpx.post(
        "http://localhost:8005/pipeline/run",
        json={"gmail_message_id": args.fixture},
        timeout=60.0
    )
    resp.raise_for_status()
    print(json.dumps(resp.json(), indent=2))

if __name__ == "__main__":
    main()
