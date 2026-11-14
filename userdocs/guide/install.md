<!-- generated from pm_mvp::docs/consumer/install @ ed0d85020f76; do not edit -->

# Install Workflow Canvas

## What You Need

Workflow Canvas is written `wfc` for short, and `wfc` is also the command you type to use it. It runs on Windows, macOS and Linux, and needs three things on your computer:

| What | Why |
|---|---|
| **Docker**, installed and running | runs each step of a pipeline |
| **git** | records which version of your code made each result |
| **Python 3.12** | runs wfc itself; no other version of Python will do, and both ways of installing wfc below bring it with them |

This page installs each of them, then wfc.

:::{admonition} An AI agent can do this with you
:class: agent-tip

If you use Claude Code, Codex or a chat assistant, add the wfc plugin as [Work with an AI Agent](tutorials/work-with-an-ai-agent.md) shows, then ask it to set you up. It takes you through the same steps and checks each one.
:::

## How to Run the Commands

Each grey box on this page holds one or more commands. You run a command by typing it into a terminal, a window that takes typed commands, and pressing Enter.

Some steps differ between Windows, macOS and Linux. Pick your system's tab below; every other set of tabs on this page follows it.

Open a terminal:

::::{tab-set}
:sync-group: os

:::{tab-item} Windows
:sync: windows

Open the Start menu, type `PowerShell`, and open **Windows PowerShell**.

- The Windows 11 app named **Terminal** opens PowerShell too, so it works as well.
- Command Prompt does not: this page's commands are for PowerShell.
:::

:::{tab-item} macOS
:sync: macos

Open the **Terminal** app: press Command+Space, type `Terminal`, and press Return.
:::

:::{tab-item} Linux
:sync: linux

Open your desktop's terminal app.
:::
::::

Copy each command, paste it into the terminal, and press Enter. Where a box holds several lines, run them one at a time from the top, and wait for each to finish before you run the next.


## Install Docker

Docker is the program that runs containers. wfc runs each step of a pipeline in one: a sealed copy of the software that step needs, which runs the same on any computer ([How wfc uses Docker](explanation/how-the-pieces-fit-together.md#docker-the-software-and-dependencies)).

Docker Desktop is free for personal use, education and small businesses; larger organisations need a paid subscription ([Docker's licence terms](https://docs.docker.com/subscription/desktop-license/)).

::::{tab-set}
:sync-group: os

:::{tab-item} Windows
:sync: windows

Install Docker Desktop, following [Docker's guide for Windows](https://docs.docker.com/desktop/setup/install/windows-install/). Then open Docker Desktop from the Start menu and wait until it shows that the engine is running. Its first start can ask for an administrator, to turn on WSL 2.

Open a new terminal and check it:

```powershell
docker run --rm hello-world
```

It prints `Hello from Docker!` when Docker is ready. If it prints an error instead:

- **`failed to connect to the docker API ... The system cannot find the file specified.`** Docker is installed but not running. Open Docker Desktop, wait until it shows that the engine is running, and run the command again.
- **`docker : The term 'docker' is not recognized ...`** The terminal was opened before Docker was installed. Close it, open a new one, and run the command again.
:::

:::{tab-item} macOS
:sync: macos

Install Docker Desktop, following [Docker's guide for Mac](https://docs.docker.com/desktop/setup/install/mac-install/). Then open Docker Desktop from your Applications folder and wait until it shows that the engine is running.

Open a new terminal and check it:

```bash
docker run --rm hello-world
```

It prints `Hello from Docker!` when Docker is ready. If it prints an error instead:

- **An error that asks whether the Docker daemon is running.** Docker is installed but not running. Open Docker Desktop, wait until it shows that the engine is running, and run the command again.
- **`command not found: docker`.** The terminal was opened before Docker was installed. Close it, open a new one, and run the command again.
:::

:::{tab-item} Linux
:sync: linux

Install [Docker Engine](https://docs.docker.com/engine/install/), then follow Docker's [post-installation steps](https://docs.docker.com/engine/install/linux-postinstall/) so that you can run `docker` without `sudo`.

Check it:

```bash
docker run --rm hello-world
```

It prints `Hello from Docker!` when Docker is ready. If it prints an error instead:

- **An error that says `permission denied`.** The post-installation steps are not done, or you have not logged out and in again since you did them.
- **An error that asks whether the Docker daemon is running.** Docker is installed but not running. Start it with `sudo systemctl start docker` and run the command again.
:::
::::

Docker has to be running whenever wfc runs a pipeline.


## Install git

git keeps the history of your code, so wfc can record exactly which version of it produced each result. It all stays on your computer, with no account needed ([How wfc uses git](explanation/how-the-pieces-fit-together.md#git-the-code)).

Install git from [git-scm.com](https://git-scm.com/install/), keeping the installer's suggested settings. Then open a new terminal and check it:

```bash
git --version
```

It prints a line that starts with `git version`.


## Install wfc

wfc is a Python program. Install it with one of two package managers for Python, uv or conda. Either one brings Python 3.12 with it. Use conda if it is what you already work with; otherwise use uv.

### With uv

[uv](https://docs.astral.sh/uv/getting-started/installation/) is a package manager for Python: it installs Python itself and Python programs. It is one small download, needs no administrator rights, and fetches Python 3.12 for you.

:::::{div} wfc-steps

1. **Install uv**

   ::::{tab-set}
   :sync-group: os

   :::{tab-item} Windows
   :sync: windows

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
   :::

   :::{tab-item} macOS
   :sync: macos

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```
   :::

   :::{tab-item} Linux
   :sync: linux

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   ```
   :::
   ::::

2. **Close the terminal and open a new one**

   A terminal finds uv only when it was opened after uv was installed.

3. **Install wfc**

   ```bash
   uv tool install --python 3.12 workflow-canvas
   ```

   uv puts wfc in a place of its own, with Python 3.12, and makes the `wfc` command work in every terminal you open from now on. There is nothing to switch on first.

   If uv warns that its tools folder `is not on your PATH`, run `uv tool update-shell` and open a new terminal.

4. **Make a folder for your projects and go into it**

   ```bash
   cd ~
   mkdir workflow-canvas
   cd workflow-canvas
   ```

   This makes a folder named `workflow-canvas` in your home folder, for the projects you create. Another name or place works as well, as long as it is on your computer's own disk and not on a network drive.

:::::

To upgrade wfc later, run `uv tool upgrade workflow-canvas`. Where wfc suggests `pip install -U workflow-canvas`, use this command instead.

### With conda

conda is a package manager for Python and other scientific software; it comes with [Miniforge](https://conda-forge.org/download/), Miniconda or Anaconda.

::::{div} wfc-steps

1. **Make an environment for wfc and install it**

   ```bash
   conda create -n wfc python=3.12
   conda activate wfc
   pip install workflow-canvas
   ```

   Run `conda activate wfc` in every new terminal before you use wfc.

2. **Make a folder for your projects and go into it**

   ```bash
   cd ~
   mkdir workflow-canvas
   cd workflow-canvas
   ```

   Keep it on your computer's own disk and not on a network drive.

::::


## Confirm the Workflow Canvas Installation

```bash
wfc --version
```

It prints the version you installed, such as `wfc 0.8.0`. That shows wfc is installed. To check that Docker and git work with it, create a project and run `wfc doctor` inside it:

```bash
wfc init --dir wfc_project_root
cd wfc_project_root
wfc doctor
```

`wfc init` makes the `wfc_project_root` folder for you, inside the folder the terminal is in. It asks where to keep the archive: press Enter to accept the suggestion. `wfc doctor` prints one line for each check, and every line should say `OK`. If one doesn't, the line under it says how to fix it.

Your folders now look like this:

```text
workflow-canvas/         the folder you made
└── wfc_project_root/    made by wfc init: your first project
```

Next, watch a complete pipeline run: stay in this project and run `wfc demo`, as [A Tour of the Demo](tutorials/wfc-demo.md) shows. To build a pipeline yourself instead, this is the project [Your First Pipeline](tutorials/getting-started.md) starts with, so carry on there from its step 3.


### If the Install Fails

The errors from the Docker check are listed with that step above. Others:

- **`ERROR: No matching distribution found for workflow-canvas`.** The Python you installed into is not 3.12. This is what `pip install workflow-canvas` says on the Python from python.org's download button, which is newer. Install wfc one of the two ways above.
- **pip installs `workflow-canvas-0.5.0`.** The Python is 3.11, where pip picks an old release of wfc without a warning. Install wfc one of the two ways above.
- **`wfc: command not found`, or `The term 'wfc' is not recognized`.** With uv, the terminal was opened before wfc was installed: open a new one, and if that does not help, run `uv tool update-shell` and open another. With conda, the environment is not active: run `conda activate wfc`.
