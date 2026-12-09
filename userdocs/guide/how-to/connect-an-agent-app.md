<!-- generated from pm_mvp::docs/consumer/how-to/connect-an-agent-app @ d5bd514242c0; do not edit -->

# Connect an Agent App

## Overview

wfc's MCP server, `wfc mcp`, lets an AI app work on your wfc project from the chat, with no terminal. The agent can look up what is registered, check, run and stop pipelines, read their results, register methods, samples and environments, try drafts and export runs. It works through the canvas, so you can watch what it does there, and it can put a pipeline into your canvas for you to load.

[MCP](https://modelcontextprotocol.io/) is the standard AI apps use to connect to tools like this one. You need wfc installed and a wfc project, as [Install Workflow Canvas](../install.md) describes.

An app that runs commands for you, such as Claude Code, can also use wfc through the plugin's skills and the `wfc` command: see [Work with an AI Agent](../tutorials/work-with-an-ai-agent.md). The MCP tools are for what touches the canvas you have open.

## Claude Desktop

Add wfc to Claude Desktop's MCP servers, with your project folder:

```{code-block} json
:caption: In Claude Desktop's claude_desktop_config.json

{
  "mcpServers": {
    "wfc": {
      "command": "wfc",
      "args": ["mcp", "--project-root", "/Users/you/Documents/my-project"]
    }
  }
}
```

On Windows, write the folder with doubled backslashes: `"C:\\Users\\you\\Documents\\my-project"`. Where the file is and how to open it from the app is in the MCP guide [Connect to local MCP servers](https://modelcontextprotocol.io/docs/develop/connect-local-servers). Restart Claude Desktop after saving it.

Then turn on Claude Desktop's **Filesystem** extension and give it your project folder only. wfc's tools do not write method folders or pipeline files; the one file they write where the agent asks is the run bundle (a zip) that `export` writes. The Filesystem extension is how the agent writes a method folder or a pipeline file into your project. Limiting it to the project folder keeps the agent out of your other files. Anthropic's [Getting started with local MCP servers on Claude Desktop](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop) shows where extensions are turned on.

One `wfc` entry works on one project. For a second project, add a second entry with another name and that project's folder.

## Claude Code

The wfc plugin starts the MCP server for you, for the folder you start Claude Code in. Add the plugin as [Work with an AI Agent](../tutorials/work-with-an-ai-agent.md#add-the-plugin) describes, then start Claude Code in your project folder. Type `/mcp` in a session to see that the `wfc` server is connected.

Claude Code can also write files and run commands itself, so it needs no Filesystem extension.

## What the agent can do

Ask in plain words: "what pipelines did I run today?", "check the pipeline I have open", "run it and tell me when it's done". The agent's tools come in six groups:

| Group | What the agent can do |
|---|---|
| Start | start the canvas for your project when it is not running, and say which project and canvas it works with |
| Look up | list modules, methods, samples, environments, drafts, runs and pipelines; read a method's inputs and outputs, a run's results and logs, and a pipeline's progress; show an output image or table |
| The Builder | read the pipeline open in your canvas, check it, draw a changed pipeline into it, and reopen anything you ran |
| Run | run a pipeline, stop it, tag or archive a run, and export runs as a bundle |
| Register | register modules, methods, samples and environments |
| Drafts | add a method folder as a draft, check it and see its draft run, and remove it |

Registering a method, removing a draft and exporting runs happen in two steps: the agent first gets the plan of what will change, and applies it only when it calls again with the plan's token. Ask it to show you the plan first.

### When the agent draws a pipeline

The agent cannot change your canvas without you. When it draws a pipeline, the Builder shows a bar, and you choose **Load** or **Dismiss**:

![The bar an agent's pipeline shows in the Builder, with Load, Dismiss and the Load agent drawings without asking checkbox](../_images/builder-agent-bar.png)

If you changed the pipeline since the agent last read it, the bar warns that loading will replace your changes:

![The bar warning that the agent's pipeline will overwrite your unsaved changes, with the Always allow checkbox](../_images/builder-agent-overwrite.png)

The agent is told what you chose. A loaded pipeline is one Ctrl+Z from what was there. The two checkboxes are saved in `~/.wfc/settings.toml` (`load_without_asking` and `always_allow`); to turn one back off, set it to `false` there.

With the canvas open in more than one browser tab, the agent works in the tab you used last and tells you which tab it used.

## Troubleshooting

**The app cannot start wfc.** Claude Desktop may not find `wfc` on its own. Put the full path of `wfc` in `"command"`: `where wfc` in a Windows terminal, or `which wfc` on macOS and Linux, prints it.

**The agent says there is no project:**

```text
wfc-mcp has no project to work in: ... Start `wfc mcp` with --project-root <your wfc project folder> (run `wfc init` there first if it is not a project yet).
```

Check the folder after `--project-root`. It must be a wfc project: run `wfc init` there if it is not one yet.

**The agent says the canvas is not running.** It can start it with its `start_canvas` tool, or you can run `wfc canvas` in the project folder.

**The agent says the canvas serves another project:**

```text
The canvas at http://127.0.0.1:8500 serves the project C:\Users\you\Documents\other-project, not this one (...).
```

Another project's canvas is on the port. Stop that canvas, or give this project its own port by adding an `env` entry to its MCP server and restarting the app, then ask the agent to start the canvas again:

```json
"env": { "WFC_CANVAS_URL": "http://127.0.0.1:8501" }
```

**The agent says no canvas page is open.** Open the canvas address in a browser: the agent reads and draws the Builder of an open page.

**After you upgrade wfc or change its MCP server entry.** The app starts wfc's MCP server once and keeps it running, with the wfc version and the settings (`--project-root` and the `env` entries) it started with. Restart Claude Desktop, or Claude Code, to use the new version or settings. A canvas started again on another port needs no restart: the MCP server finds it from the project's record, unless `WFC_CANVAS_URL` is set.

**Something else.** wfc-mcp logs every call in `.wfc/logs/mcp.log` in your project, and a canvas the agent started logs to `.wfc/logs/canvas.log`. Set `WFC_MCP_LOG_LEVEL` to `DEBUG` in the server's `env` for more detail.
