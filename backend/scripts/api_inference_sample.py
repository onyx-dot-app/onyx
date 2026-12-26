import argparse
import json
import os

import requests


def create_new_chat_session(onyx_url: str, api_key: str | None) -> str:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    session_endpoint = onyx_url + "/api/chat/create-chat-session"

    response = requests.post(
        session_endpoint,
        headers=headers,
        json={"persona_id": 0},  # Global default Persona/Assistant ID
    )
    response.raise_for_status()

    new_session_id = response.json()["chat_session_id"]
    return new_session_id


def process_question(onyx_url: str, question: str, api_key: str | None) -> None:
    message_endpoint = onyx_url + "/api/chat/send-chat-message"

    chat_session_id = create_new_chat_session(onyx_url, api_key)

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None

    data = {
        "message": question,
        "chat_session_id": chat_session_id,
    }

    with requests.post(
        message_endpoint, headers=headers, json=data, stream=True
    ) as response:
        response.raise_for_status()

        for line in response.iter_lines():
            if not line:
                continue
            packet = json.loads(line)

            if packet.get("error"):
                raise RuntimeError(packet["error"])

            # Metadata lines, such as the message IDs, have no "obj".
            obj = packet.get("obj", {})
            if obj.get("type") == "message_start":
                print()
            elif obj.get("type") == "message_delta":
                print(obj["content"], end="", flush=True)

    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sample API Usage")
    parser.add_argument(
        "--onyx-url",
        type=str,
        default="http://localhost:80",
        help="Onyx URL, should point to Onyx nginx.",
    )
    parser.add_argument(
        "--test-question",
        type=str,
        default="What is Onyx?",
        help="Test question for new Chat Session.",
    )

    # Not needed if Auth is disabled
    # Or for Onyx MIT API key must be replaced with session cookie
    api_key = os.environ.get("DANSWER_API_KEY")

    args = parser.parse_args()
    process_question(
        onyx_url=args.onyx_url, question=args.test_question, api_key=api_key
    )
