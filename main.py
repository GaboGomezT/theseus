import json

import anthropic


# ---------- Tools ----------
# A tool has two parts:
#   1. A definition we send to Claude (name, description, input schema)
#   2. A Python function we run when Claude asks for it


def read_file(input):
    with open(input["path"]) as f:
        return f.read()


READ_FILE_DEFINITION = {
    "name": "read_file",
    "description": (
        "Read the contents of a given relative file path. "
        "Use this when you want to see what's inside a file. "
        "Do not use this with directory names."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The relative path of a file in the working directory.",
            },
        },
        "required": ["path"],
    },
}

TOOLS = [READ_FILE_DEFINITION]            # what Claude sees
TOOL_FUNCTIONS = {"read_file": read_file}  # what we actually run


def execute_tool(block):
    print(f"\033[92mtool\033[0m: {block.name}({json.dumps(block.input)})")
    try:
        result = TOOL_FUNCTIONS[block.name](block.input)
        return {"type": "tool_result", "tool_use_id": block.id, "content": result}
    except Exception as e:
        # Errors go back to Claude too, so it can see what went wrong and try something else
        return {"type": "tool_result", "tool_use_id": block.id, "content": str(e), "is_error": True}


# ---------- Agent loop ----------


def main():
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from your environment
    conversation = []               # the whole chat history; we resend it on every turn

    print("Chat with Claude (ctrl-c to quit)")
    read_user_input = True
    while True:
        # Only ask the human for input if Claude isn't in the middle of using tools
        if read_user_input:
            try:
                user_input = input("\033[94mYou\033[0m: ")
            except (KeyboardInterrupt, EOFError):
                break
            conversation.append({"role": "user", "content": user_input})

        response = client.messages.create(
            model="claude-sonnet-5-5",
            max_tokens=16000,
            tools=TOOLS,
            messages=conversation,
        )

        # Save Claude's reply so it remembers it next turn
        conversation.append({"role": "assistant", "content": response.content})

        tool_results = []
        for block in response.content:
            if block.type == "text":
                print(f"\033[93mClaude\033[0m: {block.text}")
            elif block.type == "tool_use":
                tool_results.append(execute_tool(block))

        if tool_results:
            # Send the results back and let Claude continue, without asking the human
            conversation.append({"role": "user", "content": tool_results})
            read_user_input = False
        else:
            read_user_input = True


if __name__ == "__main__":
    main()
