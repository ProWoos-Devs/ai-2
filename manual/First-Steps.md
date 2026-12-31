## The setup wizard

At your first login a window titled "AI-2 setup" opens by itself and walks you through everything. It appears together with the desktop, says "AI-2 setup is starting, please wait..." and begins a few seconds later. It speaks English, Spanish or German, following the language you picked in the installer. It scans the computer, tunes the system for its [[tier|Capability Tiers]] (asks for your password once), installs the AI engine build for your CPU, measures what the machine can really do (the [[AI Score|AI Score and Benchmarks]]), recommends a model that fits and offers to download it. A few minutes, three questions.

The wizard finishes even without a network. It tunes the machine and installs the engine, then says the model and AI Score are pending and offers to come back when you are online. It keeps a transcript (`wizard.log`) and a report (`wizard.json`), and a re-run opens with a one-line summary of what the last run did.

If you closed it, run it again any time:

```
ai-2 wizard
```

Unattended setup runs with `ai-2 wizard --yes`.

## Chat right away

A small starter model (Gemma 3 270M, about 242 MB) comes on the ISO, so you can chat the moment the install finishes, even offline. It is fast and light, but it is not the smartest model, sub-1B models are fluent but unreliable on facts and arithmetic. Once you are online, AI-2 measures your machine and can fetch a model that genuinely fits it, see [[Models]].

Open the chat with **Applications > AI-2 > AI-2 Chat (Gopher)**, or in a terminal:

```
ai-2 chat
```

It opens the AI-2 Gopher app on the chat page, with no browser. Type your question in the box at the bottom and press Enter. The answer appears line by line, above it, and the conversation stays on the page. On a slow computer the very first answer can take more than a minute. AI-2 then keeps its reading of its own instructions on disk, so later ones start sooner.

Conversations are saved on this computer as you go, in `~/.local/share/ai2/chats/`, and only your account can read them. **Earlier conversations** lists them, and choosing one lets you carry on where you left off. **Delete this conversation** removes it from the disk. A long conversation gets slower, and once it no longer fits the model, the model reads only the most recent part, although the page still shows it all. The terminal chat saves nothing.

Since AI-2 0.29.4 the chat looks in the Knowledge Packs on this computer before it asks the AI. When one of them covers your question you get the passages themselves, each with its source, and the AI writes nothing. From the release after 0.29.5, when the topic has a short answer and your question matched that answer or anything above it in the topic, the chat shows that short answer in place of the matched passage. **Read the complete topic**, under the question box, opens the whole document, and the Back arrow returns to the conversation. When none does, the AI answers under a line saying that the answer comes from the model's memory, has no source and may be wrong. A small model can be wrong and sound sure, so check anything that matters. From the release after 0.29.5, when a Knowledge Pack from the catalog that is not on this computer would show a passage for your question, the chat names it above that line and says how to get it, with **Applications > AI-2 > Knowledge Packs** or `ai-2 knowledge install ID`. It is only a pointer. The Knowledge Pack may cover the question, getting it needs an internet connection, and the AI still answers. Once that Knowledge Pack is installed, the saved conversation no longer tells you to get it. [[Knowledge-Packs]] says which ones the chat can name.

Since AI-2 0.40.0, four Knowledge Packs are treated with more care, because a wrong procedure is worse than none: First Aid, Water and Sanitation, Food Without Power and Staying Warm Safely. When a topic of one of them is the closest to your question, the AI usually does not answer by itself and no Knowledge Pack is suggested. Two things are let through as before: a message that is only a greeting or thanks, and, when the match with that topic is weak, a question that a Knowledge Pack you do not have plainly covers better, which the chat then names. If that topic stands clearly ahead, the chat shows its passage alone. If two of their topics are close together, or the closest one is not a sure match, the chat shows the titles of the three closest topics and nothing else. Each title is an item under the question box that opens the whole topic. One more item, **None of these topics, ask the AI model**, puts your question to the AI, under a line saying that the answer has no source and may be wrong. Some ordinary questions get that list too, more of them on a computer with few Knowledge Packs, since the chat cannot always tell them apart, and that item is the way on. When none of those four is on the computer, as on a new installation, the chat can still tell that one of them would be the closest to your question, from a short signature of every Knowledge Pack that comes with AI-2. It then says that this may be a question about health or safety, that the AI has not answered by itself, and to get help near you if it is an emergency. Under the question box are **Find Knowledge Packs for this**, which names the ones that may be relevant and how to install them, and **Ask the AI model anyway**. The same happens on a computer that has some of the four and not the one your question needs. The chat does not notice every such question, and an ordinary one sometimes gets the warning. It works for questions in English; in other languages the chat may not notice.

Since AI-2 0.41.0, the chat shows a passage by itself only when it matches your question well, and a second passage only when it matches almost as well as the first. When the closest topic is a weaker match, the chat does not show it as an answer and the AI does not answer by itself either. The chat says that it is not sure it found an answer in your Knowledge Packs, and shows one or two titles. Each title is an item under the question box that opens the whole topic, and **None of these topics, ask the AI model** puts your question to the AI. This says nothing about what your question is about, only how sure the search is. The care for the four Knowledge Packs above comes first.

From the release after 0.31.0, when the AI answers a follow-up and an earlier answer in the same conversation came from a Knowledge Pack, the chat names that Knowledge Pack above the answer and adds a last item, **Ask "<title>" this question**. It searches only that Knowledge Pack, with your earlier question and the new one together, and shows the closest passages without asking the AI. The chat offers it only while you stay on the same subject, so it may not appear, and now and then it appears for a question on something else.

**Search Knowledge Packs**, under the box on the chat page, looks things up in the Knowledge Packs on this computer without asking the AI, and needs no internet. Choose **Search all installed Knowledge Packs** and type what you want to know. The results are headed **Closest passages**, because they are the original text nearest to your question, and a passage may not answer it. Each one names its source, and **Read the complete topic** opens the whole document. The Back arrow returns through the results to your conversation, as you left it. Each search stands alone and does not use the conversation. On a 2011 laptop the first search takes about 11 seconds and later ones about 3. From the release after 0.42.3, **Applications > AI-2 > Knowledge Packs** also lets you read a Knowledge Pack without searching: **Open** shows its list of topics and **Find in titles** finds a topic by the words of its title, with no search model. Knowledge Packs are explained on [[Knowledge-Packs]], and more can be downloaded from the catalog at https://github.com/ProWoos-Devs/ai2-knowledge.

The AI stops by itself when you have not used it for a while, or stop it now with `ai-2 stop`.

**Applications > AI-2 > AI-2 Chat (Browser)**, or `ai-2 chat --browser`, opens a chat page in the browser instead. It is the slowest and heaviest of the three on an old computer, and it does not use the saved conversations. Its address bar says "Not Secure" because the page is served by your own computer at 127.0.0.1. Nothing leaves the machine, there is nothing to secure. It opens in Firefox ESR, the browser AI-2 comes with.

On a low-end PC the better way is **Applications > AI-2 > AI-2 Chat (Terminal)**, or:

```
ai-2 chat --terminal
```

Same AI, no browser around it, so it appears faster and leaves the browser's memory free for the model. It also works over SSH, and is what `ai-2 chat` uses automatically when there is no graphical display. Enter sends, `/new` starts a fresh conversation, Ctrl-C during an answer stops just that answer.

## The same steps by hand

```
ai-2 detect          # what AI-2 sees: CPU, RAM, GPU, disk, init system
ai-2 tier            # the capability tier assigned to this machine, and why
sudo ai-2 init --apply   # tune the system for the tier
ai-2 benchmark       # measure real speed, compute the AI Score
ai-2 recommend       # which local model fits, and when to go remote
ai-2 model pull      # download the recommended model
ai-2 chat            # start the local AI and open the chat page
```

The full list is on [[Commands]]. Every command has `--help`, and `AI-2` works as a synonym for `ai-2` everywhere.

## Read a web page as text

Firefox comes with **Gopher Reader**, the **>_** button on its toolbar (or Alt+Shift+0). It turns the page you are on into plain text with numbered links, on the article alone or the full page. **Open in Gopher app** saves that copy and opens it in the AI-2 Gopher app, so you can close Firefox, which is the heaviest program on an old computer, and keep reading. Saved pages stay in the app's **Saved web pages** without the internet. Nothing is sent anywhere; the copy is made from the page already loaded.

You can remove it in Firefox under Menu > Add-ons and themes > Extensions, and it does not come back.

## Staying up to date

AI-2, the AI engine and the model catalog all update the normal Artix/Arch way, from AI-2's signed package repository that is already configured. One command, or Applications > Software Updates:

```
ai-2 update
```

It runs `sudo pacman -Syu`, printing the command first, and then finishes the update for your account (see Updates in [[FAQ and Troubleshooting]]). Typing `sudo pacman -Syu` yourself is fine too; what it leaves for your account is finished at your next login.

Being based on Artix means a rolling release, you update, you never reinstall for a new version. AI-2 checks for updates passively and tells you when some are waiting.

## Lean by design

AI-2 ships only what it needs, the desktop, a browser, a text editor and the AI engine. Anything you miss is one command away:

```
sudo pacman -S atril          # PDF viewer
sudo pacman -S cups           # printing
sudo pacman -S vlc            # media player
sudo pacman -S libreoffice-still
```
