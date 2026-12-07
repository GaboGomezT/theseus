import json
import os

import anthropic


# ---------- Tools ----------
# A tool has two parts:
#   1. A definition we send to Claude (name, description, input schema)
#   2. A Python function we run when Claude asks for it


# ---------- Guardrail ----------
# Claude picks the paths, so we check every path in *our* code before touching the disk.
# Telling Claude "please don't read .env" in a prompt isn't enough; this is enforced.


def is_blocked(path):
    # realpath resolves "../", "./x/../.env" and symlinks, so tricks like a link pointing at .env are caught
    name = os.path.basename(os.path.realpath(path))
    return name == ".env" or name.startswith(".env.")  # .env, .env.local, .env.production, ...


def check_allowed(path):
    if is_blocked(path):
        raise PermissionError(f"access denied: {path}")


def read_file(input):
    check_allowed(input["path"])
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

SKIP_DIRS = {".git", ".venv", "__pycache__"}  # thousands of files Claude doesn't need to see


def list_files(input):
    root = input.get("path") or "."
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]  # don't descend into these
        for d in dirnames:
            files.append(os.path.relpath(os.path.join(dirpath, d), root) + "/")  # trailing / = directory
        for f in filenames:
            if is_blocked(os.path.join(dirpath, f)):
                continue  # don't even reveal that it exists
            files.append(os.path.relpath(os.path.join(dirpath, f), root))
    return json.dumps(sorted(files))


LIST_FILES_DEFINITION = {
    "name": "list_files",
    "description": (
        "List files and directories at a given path. "
        "If no path is provided, lists files in the current directory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Optional relative path to list files from. Defaults to current directory if not provided.",
            },
        },
        # no "required": path is optional
    },
}


def edit_file(input):
    path = input.get("path", "")
    old_str = input.get("old_str", "")
    new_str = input.get("new_str", "")

    if not path or old_str == new_str:
        raise ValueError("invalid input parameters")
    check_allowed(path)  # editing could also leak it ("is old_str in the file?") or overwrite it

    # File doesn't exist + nothing to replace = create it
    if not os.path.exists(path):
        if old_str != "":
            raise FileNotFoundError(f"file not found: {path}")
        return create_new_file(path, new_str)

    if old_str == "":
        raise ValueError("old_str can't be empty when editing an existing file")

    with open(path) as f:
        content = f.read()

    if old_str not in content:
        raise ValueError("old_str not found in file")

    with open(path, "w") as f:
        f.write(content.replace(old_str, new_str))
    return "OK"


def create_new_file(path, content):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)  # create parent folders if needed
    with open(path, "w") as f:
        f.write(content)
    return f"Successfully created file {path}"


EDIT_FILE_DEFINITION = {
    "name": "edit_file",
    "description": (
        "Make edits to a text file. "
        "Replaces 'old_str' with 'new_str' in the given file. "
        "'old_str' and 'new_str' MUST be different from each other. "
        "If the file specified with path doesn't exist, it will be created."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The path to the file",
            },
            "old_str": {
                "type": "string",
                "description": "Text to search for - must match exactly and must only have one match exactly",
            },
            "new_str": {
                "type": "string",
                "description": "Text to replace old_str with",
            },
        },
        "required": ["path", "old_str", "new_str"],
    },
}


TOOLS = [READ_FILE_DEFINITION, LIST_FILES_DEFINITION, EDIT_FILE_DEFINITION]  # what Claude sees
TOOL_FUNCTIONS = {                                                           # what we actually run
    "read_file": read_file,
    "list_files": list_files,
    "edit_file": edit_file,
}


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
