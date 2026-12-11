# Jarvis on WhatsApp

A personal AI agent that lived on WhatsApp. The experiment is finished and the code is released as-is.

> **Archived. No maintenance, no support.** Pierre Guillou will not develop this project further and will not answer issues, pull requests, or support requests. You may fork it and carry it forward if you credit him (see [License](#license)). **Using this code means you accept the [Warning](#warning) below.**

## Origin of the project

The Jarvis on WhatsApp project started in **September 2026** on the **Abacus.AI SuperComputer** offer. For a minimum cost of 20 dollars per month, this service provides an online virtual machine running 24/7, on which it is possible to install **OpenClaw** together with an API key — for example from OpenRouter — making it possible to run a permanent agent powered by the best AI models.

This combination of low financial cost and high AI capability gave Pierre Guillou the idea of building a **personal AI agent living on WhatsApp**. The project began well before Meta's announcements around its own assistant initiatives, and before comparable products from other major AI labs. Some assistants already existed — one behind a waitlist, another through its own dedicated application — while Pierre Guillou's project bet on **WhatsApp, the application most people use every single day**.

The name **Jarvis** was chosen in homage to Tony Stark's personal digital assistant in *Iron Man*. Like his fictional counterpart, Pierre Guillou's Jarvis was designed to assist him daily.

## What Jarvis was built to do

Jarvis assisted its user across a wide range of everyday tasks:

- **Email**: reading the inbox and writing replies.
- **Calendar**: managing the user's schedule.
- **Multimedia creation**: document writing and image/audio generation.
- **Web monitoring**: continuous watches and scheduled digests.
- **Online actions**: operating on websites protected by login and password, through an encrypted credential vault.
- **Anticipation**: predicting needs and requests by continuously analyzing available data (conversations, emails, calendar, and more).
- **Constant self-improvement**: AI-driven analysis of the user's feedback on Jarvis's behavior, speech, actions, mistakes and successes — a continuous learning loop over the user's profile, preferences, habits, and personal and family history.

Before the project ended, the roadmap already included online purchases, banking access, and coordination of personal and professional projects such as application generation.

From a functional standpoint, Jarvis could interact with its user on their personal WhatsApp number **in writing, by voice, through text transcription, and in multiple languages**. Under the hood, it relied on an intelligent self-improvement model — both technical and behavioral — powered by AI monitoring and analysis models running permanently in the back office.

## Why the project was stopped

Pierre Guillou decided to stop the project **while it was working** and delivering on Jarvis's very purpose: assisting him daily.

Starting in early November 2026, major AI companies moved into exactly this space: Meta published its own assistant initiative (Muse), and another leading assistant reached its version 1 as Grok Bot from SpaceX Super Intelligence and Instinct by Spear Street Technology, Inc. — showing that the industry had embraced the goal of giving everyone a personal AI assistant, whether free at the entry level or at a subscription price point. The discovery of several other private and open-source personal-assistant projects in different countries as Dots (from OpenAI), Duets (from Anthropic), OpenBot (from Synthetify Labs and Akudama GmbH also associated with Nightly Labs) and Twin (from Twin Labs SAS) finished convincing Pierre Guillou that **his project's core intuition was fully validated** — but that taking it further would require a serious analysis of the competition and community-driven open-source work.

The decision was therefore made to:

1. End the project in its current form.
2. **Release the source code as open source on GitHub.**
3. Free up Pierre Guillou's time for an advanced, detailed study of the main personal assistants on the market.

That study, planned to conclude at the end of 2026, will feed Pierre Guillou's next project — also based on AI agents — which he will communicate about in due course.

- LinkedIn: <https://www.linkedin.com/in/pierreguillou/>
- X (Twitter): <https://x.com/pierre_guillou>

## Project status

**This repository is an archive.** It is published so that the community can learn from it, reuse parts of it, or continue the experiment.

- No maintenance, no support, no compatibility or security updates are provided by the creator.
- Issues and pull requests will not be answered by the creator.
- Everything is provided **as-is**, with fresh Git history and no private data.

If you want to continue the project, fork it and make it your own — you are explicitly welcome to do so.

## What is included

- A root WhatsApp orchestrator and specialist agent instructions (`agents/`), driven by the root [AGENTS.md](AGENTS.md).
- OpenClaw plugins for delegation, media intake, guardrails, scheduling, and delivery (`plugins/`).
- Python and JavaScript tools for documents, audio, images, web research, email, calendars, and a local wiki (`scripts/`).
- Optional systemd units and nginx templates (`deploy/`).
- Focused unit tests for several critical execution and registry guards (`tests/`).

The repository contains **no** WhatsApp session, conversation database, personal wiki, credentials, usage records, logs, backups, or private operational history. Runtime directories (`wiki/`, `memory/`, `media/`, `archive/`, `backups/`, `system/*` state folders) are kept as an empty skeleton (`.gitkeep` or a short `README.md`); their contents are excluded by `.gitignore`.

Anonymized templates are provided: copy `USER.example.md`, `MEMORY.example.md`, `DREAMS.example.md` and `system/user_profile/user-knowledge.example.md` to `USER.md`, `MEMORY.md`, `DREAMS.md` and `system/user_profile/user-knowledge.md`, then replace the `XXXX` placeholders. The real files are git-ignored.

## Warning

**Stop here before you run anything.** By downloading, cloning, running, deploying, modifying, forking, or sharing this repository, you accept this warning. If you do not accept it, do not use the code.

This project is an archived experiment. Pierre Guillou provides it for free, as-is, and finished. He is not your supplier, host, agent, advisor, or support contact. He does not maintain the code, does not watch how you use it, and does not answer issues, pull requests, or requests for help.

The software and all files in this repository are provided **"AS IS"**, without warranty of any kind, express or implied, including warranties of title, non-infringement, merchantability, fitness for a particular purpose, security, accuracy, or uninterrupted operation. The entire risk as to quality, performance, and consequences is yours. You pay every cost of repair, loss, or correction.

You alone decide to run it, and you alone bear what follows, including a ban or sanction by WhatsApp or Meta, a breach of their terms, messages or actions sent in your name, loss or leak of data, messages, or credentials, unwanted spending, a security flaw, harm to you or to another person, and any claim by a third party.

To the maximum extent permitted by applicable law, you release Pierre Guillou and waive every claim, action, and proceeding against him, in contract, tort (including negligence), statute, or any other theory, arising out of this repository or out of its use, inability to use it, or distribution. This includes direct, indirect, special, incidental, consequential, and punitive damages, loss of data, loss of profits, and business interruption, even if he was told such damage was possible. His total liability, if a mandatory rule leaves any, is zero.

If you give this code to anyone else, or if you offer support, a warranty, or a paid service around it, you do so in your own name only. You will defend Pierre Guillou and pay any loss, cost, and legal fee he incurs because of your use, your deployment, or that redistribution.

You alone comply with the law and with the terms of WhatsApp, Meta, and every other service you connect. Nothing here is legal, financial, medical, or other professional advice. The name Jarvis is a homage. This project is not affiliated with Marvel, Disney, or the makers of Iron Man.

If a sentence of this warning is held invalid, the rest stays in force. This warning adds to the MIT License in the file `LICENSE`. It does not replace it. Where both speak, the reading that protects the author applies, to the maximum extent permitted by law.

## Getting started

This is experimental software: expect to read the code, adapt it to your own environment, and make your own security and privacy decisions before running it. The steps below come after the [Warning](#warning). Running the code means you accept it, including the release of claims against Pierre Guillou.

1. Read [system/docs/SYSTEM.md](system/docs/SYSTEM.md) for the architecture.
2. Follow [deploy/DEPLOY.md](deploy/DEPLOY.md) for cautious local setup notes.
3. Validate the source with [system/docs/TESTS.md](system/docs/TESTS.md).

### Important before running

Do not connect this code to a personal WhatsApp account or give it personal credentials without reviewing its behavior. Several components can send messages, schedule jobs, modify local state, or invoke external services. Install only the units you need, keep credentials outside Git, and test in an isolated environment. The original deployment was highly customized; configuration and some operational scripts will require adaptation. Running this code means you accept the [Warning](#warning) above, including the release of claims against Pierre Guillou.

## License

Released under the **MIT License** — see [LICENSE](LICENSE). Vendored components retain their own licenses and notices.

The MIT License permits almost any use, including modification and redistribution, with one obligation: **the copyright notice must be preserved**. If you reuse, fork, or build upon this project, please credit the original creator: **Pierre Guillou** — [LinkedIn](https://www.linkedin.com/in/pierreguillou/) · [X](https://x.com/pierre_guillou).
