# Beginner Setup Guide for macOS

This guide is a simpler, Mac-only version of [SETUP.md](SETUP.md). It assumes you have never used the Terminal. Go through it from top to bottom, one step at a time.

---

## Before you start: the two places you type things

This guide sends you to **two different places**. Each command is labelled with where it goes.

| Label | Where it goes | What it looks like |
|-------|---------------|--------------------|
| 🖥️ **TERMINAL** | The macOS **Terminal** app | A window with a line ending in `%`, like `yourname@MacBook ~ %` |
| 💬 **CLAUDE** | The **Claude Code** chat, *after* you have started Claude | A box where you type messages to Claude. Commands start with `/` |

### How to open Terminal

1. Press **⌘ Command + Space** to open Spotlight search.
2. Type **Terminal** and press **Return**.
3. A window opens. That's the Terminal.

### How to run a Terminal command

1. Click the **copy** button on the command's grey box (or select the text and press **⌘ C**).
2. Click inside the Terminal window.
3. Press **⌘ V** to paste.
4. Press **Return** to run it.
5. Wait until you see the `%` line again before you run the next command.

> 💡 If Terminal asks for your **password**, type your Mac login password and press **Return**. **Nothing appears while you type, not even dots.** That's normal.

> 💡 If a command says `command not found` right after you installed something, **quit Terminal (⌘ Q) and open it again**. That fixes it most of the time.

---

## Step 1: Install Apple's developer tools (includes Git)

Git downloads the project. Apple ships it in its free "Command Line Tools".

🖥️ **TERMINAL**
```bash
xcode-select --install
```

A pop-up appears. Click **Install**, accept the license, and wait for it to finish (5–15 minutes).
If it says *"command line tools are already installed"*, that's fine. Move on.

**Check it worked:**

🖥️ **TERMINAL**
```bash
git --version
```
You should see something like `git version 2.x.x`.

---

## Step 2: Install Homebrew (the Mac app installer for the Terminal)

Homebrew makes installing the other tools a single command each.

- Website: <https://brew.sh>
- Install guide: <https://docs.brew.sh/Installation>

🖥️ **TERMINAL**
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Press **Return** when it asks, and type your Mac password if it asks for it.

⚠️ **Important:** at the end, Homebrew prints a section called **"Next steps"** with 2–3 commands. **Copy and run those exact commands.** On most modern Macs (Apple Silicon: M1, M2, M3, M4…) they are:

🖥️ **TERMINAL**
```bash
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
```
```bash
eval "$(/opt/homebrew/bin/brew shellenv)"
```

**Check it worked:**

🖥️ **TERMINAL**
```bash
brew --version
```

---

## Step 3: Install Python

The salary tool and some helper scripts need **Python 3.10 or newer**.

**First check if you already have it:**

🖥️ **TERMINAL**
```bash
python3 --version
```

- If you see `Python 3.10` or a higher number, **skip to Step 4**.
- If not, install it with Homebrew:

🖥️ **TERMINAL**
```bash
brew install python
```

You can also download the installer from <https://www.python.org/downloads/macos/>. Open the `.pkg` file and click through the installer.

---

## Step 4: Install LaTeX (turns your CV and cover letter into PDFs)

The framework writes your CV and cover letter as `.tex` files. **MacTeX** turns them into PDFs.

- Download page: <https://tug.org/mactex/mactex-download.html>
- Install guide: <https://tug.org/mactex/>

**Easiest option: Homebrew** (big download, about 5 GB, so give it time):

🖥️ **TERMINAL**
```bash
brew install --cask mactex-no-gui
```

**Or download it in your browser:** download `MacTeX.pkg` from the link above, double-click it, and click through the installer.

When it finishes, **quit Terminal (⌘ Q) and open it again**, then check:

🖥️ **TERMINAL**
```bash
lualatex --version
```
```bash
xelatex --version
```
Both should print a version number, not `command not found`.

---

## Step 5: Install Claude Code

Claude Code is the AI assistant that runs this project. You need a paid **Claude Pro or Max** subscription, or an Anthropic API account.

- Install guide: <https://code.claude.com/docs/en/setup>
- Plans: <https://claude.com/pricing>

🖥️ **TERMINAL**
```bash
curl -fsSL https://claude.ai/install.sh | bash
```

Then quit and reopen Terminal, and check:

🖥️ **TERMINAL**
```bash
claude --version
```

> 💡 **Prefer an app over the Terminal?** You can also use the **Claude desktop app** (<https://claude.com/download>). Open the **Code** tab, choose the `ai-job-search` folder as the project, and type the 💬 **CLAUDE** commands from this guide there.

---

## Step 6: Download the project

This puts the project in a folder called `ai-job-search` inside your home folder.

🖥️ **TERMINAL**
```bash
cd ~
```
```bash
git clone https://github.com/ai-job-search-dev/ai-job-search.git
```

> Already have the `ai-job-search` folder? Skip this step.

> 🔒 **Privacy:** `/setup` writes your personal details into files in this folder. **Don't push the folder to a public GitHub repository.** Keeping it only on your Mac is perfectly fine.

---

## Step 7: Add your documents

Open the project's `documents` folder in Finder:

🖥️ **TERMINAL**
```bash
open ~/ai-job-search/documents
```

Drag your files into the matching subfolder:

| Put this… | …in this folder |
|-----------|-----------------|
| Your CV(s) | `cv/` |
| LinkedIn profile PDF (LinkedIn → your profile → **More** → **Save to PDF**) | `linkedin/` |
| Degree certificates, transcripts, course certificates | `diplomas/` |
| Reference / recommendation letters | `references/` |
| Portfolio or project write-ups | `projects/` |

**File types that work:** `.pdf`, `.md`, `.txt`, `.tex`
**File types that don't work:** `.docx`, `.jpg`, `.png`, `.zip`. Convert them first:

- **Word file (.docx):** open it in Word or Pages → **File → Export / Save As → PDF**.
- **Photo or scan (.jpg / .png):** open it in **Preview** → **File → Export as PDF…**
- **Zip file:** double-click it to unzip, then move the PDFs inside it.

> ⚠️ Only use the folder names above. A folder you create yourself (for example `Certificates/`) is **not** read by `/setup` **and is not protected from Git**. Move its files into `diplomas/`.

---

## Step 8: Start Claude and run the setup

Go into the project folder and start Claude:

🖥️ **TERMINAL**
```bash
cd ~/ai-job-search
```
```bash
claude
```

The first time, Claude asks you to **log in** (a browser window opens) and asks whether you **trust this folder**. Choose **Yes**.

Now you are inside Claude. Type this and press **Return**:

💬 **CLAUDE**
```
/setup
```

Claude offers three ways to build your profile. If you added files in Step 7, pick **Path A (documents folder)**. Then answer Claude's questions. When Claude asks permission to create or edit files, read the request and approve it.

To leave Claude and return to the normal Terminal, type `/exit` or press **Ctrl + C** twice.

---

## Step 9: Apply for a job

Start Claude again if it isn't running (`cd ~/ai-job-search`, then `claude` in 🖥️ **TERMINAL**). Then:

💬 **CLAUDE** (with a job link)
```
/apply https://example.com/the-job-posting-link
```

💬 **CLAUDE** (or paste the job text instead)
```
/apply paste the full job description here
```

Claude checks how well you fit, asks if you want to continue, then writes a tailored CV and cover letter.

---

## Step 10: Turn the CV and cover letter into PDFs

You can just ask Claude in 💬 **CLAUDE**:

```
Please compile my new CV and cover letter to PDF and open them.
```

Or do it yourself. Replace `main_company_role.tex` with the real file name Claude created:

🖥️ **TERMINAL**
```bash
cd ~/ai-job-search/cv && lualatex main_company_role.tex && open main_company_role.pdf
```

🖥️ **TERMINAL**
```bash
cd ~/ai-job-search/cover_letters && xelatex cover_company_role.tex && open cover_company_role.pdf
```

---

## Optional extras (skip these at first)

| Tool | What it's for | Install (🖥️ TERMINAL) |
|------|---------------|-------------------------|
| **Bun** | Only needed if you add job-board search tools (see [SETUP.md](SETUP.md), section 3) | `brew install oven-sh/bun/bun` (guide: <https://bun.sh/docs/installation>) |
| **Poppler** | Lets `/apply` check that job-application systems can read your CV PDF | `brew install poppler` |

---

## Quick fixes

| Problem | Fix |
|---------|-----|
| `command not found: brew` | Run the two "Next steps" commands from Step 2, then reopen Terminal |
| `command not found: lualatex` | Quit and reopen Terminal. Still broken? Run `eval "$(/usr/libexec/path_helper)"` |
| `command not found: claude` | Quit and reopen Terminal, or run the Step 5 install again |
| `/setup` does nothing / "unknown command" | You're not in the project folder. Exit Claude, run `cd ~/ai-job-search`, then `claude` again |
| Claude ignores one of your documents | It's probably a `.docx`, `.jpg` or in the wrong folder. See Step 7 |

For more detail (Windows, minimal LaTeX installs, updating the project), see the full [SETUP.md](SETUP.md).
