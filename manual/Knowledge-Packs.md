A knowledge pack is a set of documents your computer can search and answer from with no internet connection, naming the source of every answer. AI-2 installs one as a collection like any other, so `ai-2 doc search` and `ai-2 doc ask` find it straight away.

**The community catalog, https://github.com/ProWoos-Devs/ai2-knowledge, is where every pack is listed with its download, and where you share one you made.** Anyone can add a pack, and the AI-2 project's own three are in it with everyone else's.

Packs exist because indexing is the slow part. Turning a book into something searchable runs at a few parts per second on a 2011 laptop and takes minutes to hours; searching it afterwards takes seconds. A pack is that slow work done once, on a fast computer, and shipped as one file.

## Using them

| Command | What it does |
|---|---|
| `ai-2 knowledge list` | The packs installed on this computer, with their version and license. |
| `ai-2 knowledge available` | The packs of the community catalog this AI-2 can fetch by name, and which of them you already have. |
| `ai-2 knowledge install ID` | Fetch one by name, check it and install it. |
| `ai-2 knowledge install FILE.ai2pack` | Install a pack file you downloaded from [the catalog](https://github.com/ProWoos-Devs/ai2-knowledge), that someone gave you, or that you made yourself. |
| `ai-2 knowledge remove ID` | Remove an installed pack. |
| `ai-2 knowledge export NAME` | Turn one of your own document collections into a pack file. |

The same can be done in **Applications > AI-2 > Knowledge Packs**, which lists the Knowledge Packs installed on this computer with **Remove** beside each one. A Knowledge Pack that comes with AI-2 has no Remove button, because a package owns its files.

Then ask, the ordinary way:

```
ai-2 doc search "how do I find a big file?"     the passages themselves, with their source
ai-2 doc ask "how do I find a big file?"        the AI answers from those passages
```

In the menu it is **Applications > AI-2 > Knowledge Packs**. Type a question at the top of the window and choose **Search**. The lists under it limit the search to one **Language** or one **Category**. It shows the closest passages from the documents on this computer, so nothing in the answer is written by the AI, and **Read the complete topic** opens the whole topic. From 0.43.1 a passage is shown from the start of its first sentence to the end of its last one, so a word such as "Soft", "Whole" or "Do not" that opens the sentence is not cut off; in older versions a passage could begin in the middle of a sentence. It also searches your own documents, which are under the category **My documents**. Up to version 0.41.1 this was an entry of its own, **Search Knowledge Packs**.

From 0.43.0 you can also read a Knowledge Pack without searching it. **Open** beside an installed Knowledge Pack shows its **Contents**, the list of its topics, and choosing a topic opens it whole with its source and license. **Find in titles** narrows the list: type a few words and it shows the topics whose title has them, and the topics whose author listed them as search terms. Beside **Search** at the top of the window, **Find in titles** does the same across the Knowledge Packs of the chosen language and category. It compares words and uses no search model, so it works at once and with nothing downloaded. It finds whole words in titles and in the author's terms, not the meaning of a question, so a question such as "How do I cool a burn?" may find nothing where **Search** would. A topic never opens by itself, and **Ask a question** takes your words back to the question box.

When a search needs a search model that is not on the computer, the window asks what to do: **Read now** goes to the titles with your words, **Download search model** gets the model, and **Search available packs** searches what can be searched as things are. **Cancel** changes nothing and the next search asks again. While a search is running, and after one that failed, **Read now** is there too, and a search that finishes later does not take you away from what you are reading. A search model that is being downloaded shows a line under the page with how far it is and **Cancel download**, also while you read. Canceling keeps your page and stops the download; what was received is kept, and a later download goes on from there. Closing the window cancels it too.

In the AI-2 chat, the **Search Knowledge Packs** button under the message box does the same from the AI-2 Gopher app (AI-2 0.28.0 with AI-2 Gopher 1.6.0 or later). It opens a menu with one search across all the Knowledge Packs on this computer, including ones installed from a file, and a search and a list of topics for each one. The results are headed **Closest passages**, because the nearest text is returned even when no Knowledge Pack covers the question. Each result names its source, **Read the complete topic** opens the whole document, and the Back arrow returns to the conversation as you left it. Nothing there is written by the AI, and each search stands alone. A search across Knowledge Packs built with different embedding models swaps the embedding engine for each one, which is much slower.

From the release after 0.29.5, when you ask the chat a question and no Knowledge Pack on this computer has a matching passage, the chat may name one Knowledge Pack from the catalog that would show a passage for it once installed. It gives the title, **Applications > AI-2 > Knowledge Packs** and the command `ai-2 knowledge install ID`, above the AI's answer, and it says "may cover it" because a close passage is not always the answer. Chat suggests packs that use a search model already used for your question. On a fresh installation, open **Applications > AI-2 > Knowledge Packs** to find your first Spanish pack.

`ai-2 doc search` needs no chat model at all, which is why it answers in seconds on an old machine where `ask` takes minutes. Both name where the text came from, down to the page for a PDF, and a pack's own licence and attribution are printed with its results.

## Making one for yourself

Open **Applications > AI-2 > Knowledge Packs** and choose **Create**. Give it a title, choose the language of the documents, then drop in text files or PDFs and paste any notes. For a scanned PDF, run text recognition first. From 0.43.0, **Search term labels (optional)** is for topics that carry a paragraph of search terms right after the title, such as "Search terms: burn, scald, hot oil": enter the heading of that paragraph as it is written in your topics, without the colon, one per line, and **Find in titles** then finds the topics by those terms. The heading can be in any language. **Create** indexes the documents on this computer. If the search model is missing, the window shows the download size first. Once the model is on disk you can create and search offline. Indexing in Spanish and other languages that use the multilingual model needs more memory than indexing in English.

Try a question in the new collection. You can reopen it under **My private collections** or in the chat's **Ask this collection**. A collection you create stays in your own account on this computer. **Save a Knowledge Pack file** makes a portable copy with the documents' searchable text. On another AI-2 computer, open **Knowledge Packs > Install from a file** and choose the copy on your USB stick. That computer also needs the matching search model.

**Prepare for community sharing** is optional. Supply the author, source credits, redistribution license and category. The window saves the Knowledge Pack file under `packs/` and a `catalog-entry.yml` with the checksum and catalog metadata. It tests the candidate with the bundled catalog validator, including a fresh install. Nothing is uploaded. To submit it, add the Knowledge Pack file and its entry to the catalog following the [community guide](https://github.com/ProWoos-Devs/ai2-knowledge/blob/main/CONTRIBUTING.md).

### From the terminal

This is the household case: a recent computer does the indexing, the old one does the asking.

```
ai-2 doc index --in recipes ~/Documents/recipes/*.pdf     on the fast computer
ai-2 knowledge export recipes -o recipes.ai2pack
```

Copy the file across, then on the old computer:

```
ai-2 knowledge install recipes.ai2pack
ai-2 doc search "how long do I boil an egg?"
```

The pack holds the documents' text and the search index, not your file paths. A pack can only be searched with the embedding model that built it, and AI-2 fetches that model for you if it is missing (on an ISO install of 2026-09-16 or later the English one is already on the machine).

A topic of a Knowledge Pack may carry a short answer for the AI-2 chat, a section headed `SHORT ANSWER` (`RESPUESTA CORTA` in a Spanish topic, `KURZE ANTWORT` in a German one), with the heading in capitals alone on its line, a blank line above and below it, once in the topic, and under it the answer in at most 150 words before the next heading in capitals. When a question in the chat matches the top of such a topic, the chat shows that answer in place of the matched passage, and a topic without the section, which is optional, is shown as before.

## The three packs that come with AI-2

Which of these are already on your computer depends on how it got AI-2.

**Installed from the ISO of 2026-09-16 or later:** all three are already there, and so is the English embedding model they need. Nothing to download, nothing to set up; `ai-2 knowledge list` shows them and `ai-2 doc search` answers straight away, with no network at all.

**An older AI-2 brought up to date:** the packs are not added by an update, because an update changes packages and not your documents. `ai-2 knowledge available` lists them and `ai-2 knowledge install ID` fetches one, which also fetches the English embedding model the first time.

| Pack | What is in it |
|---|---|
| `ai2-help` | AI-2's own documentation, so a machine with no working network can still answer "how do I get the WiFi working?" |
| `linux-essentials` | Twenty everyday tasks on a Linux machine, written for AI-2 (which runs runit, so `systemctl` does not exist here) |
| `everyday` | 196 countries with their capitals, currencies, official languages and country codes, from Wikidata |

All three are English and share one embedding model, so installing a second and third pack costs only the pack. `ai-2 knowledge available` gives the size of each as it is today.

These three are there to show what a pack does. Every other pack comes from the community catalog: `ai-2 knowledge browse` lists them, including First Aid, and installs the ones you pick.

## Reading them in a browser, on a phone or another computer

One computer with AI-2 can let every phone, tablet and computer on the same network read its Knowledge Packs. Those devices need only a browser, and none of it needs the internet.

On the computer with AI-2, open **Applications > AI-2 > Knowledge Packs** and choose **Share**, then **On the network you are using**. The window shows the address to open on the other devices, a QR code that a phone's camera can read, and the Knowledge Packs it shares. **Stop sharing**, or closing the window, ends it, and so does losing that network address.

The same from a terminal, without the QR code:

```
ai-2 share
```

It prints the address to open on the other devices, for example `http://192.168.1.20:7080/`, and the names of the Knowledge Packs it shares. If the computer has more than one network address, it lists them and you pick one with `--host ADDRESS`. The first page has a search box and the Knowledge Packs under their categories, the same ones as in the catalog, and every topic opens as one page to read. Where there is more than one language, links above the list show the Knowledge Packs in one of them.

### Where there is no Wi-Fi

A classroom without Wi-Fi, a power cut, a tent. In the same window choose **Share**, **With a Wi-Fi network of its own**, then **Start the network**. The computer makes a small Wi-Fi network itself, with no router and no internet. The window shows two steps for the other devices: join the network, with its name, password and a QR code, and open the address, with a second QR code.

- A phone may say that the network has no internet. That is right, stay connected to it.
- The devices that join reach the Knowledge Packs and nothing else. They get no internet through the computer, even when it has it, and do not reach its other programs, its other networks or each other.
- If the computer was on a Wi-Fi network, it leaves that one meanwhile and goes back to it afterwards. A connection by cable stays.
- The name and the password are new each time, and the network ends with **Stop sharing**, when the window closes, or if the program stops for any other reason.
- Not every Wi-Fi card can make a network. The window says so, and then a router with no internet or the hotspot of a phone does the same job: connect the computer and the other devices to it and choose **On the network you are using**.
- You have to be logged in at the computer itself. It does not work from a remote login, and `ai-2 share` does not make a network.

### Who can read them, and what

- **Who can read them:** everyone who can reach that address, without a password. On a shared Wi-Fi, that is everyone on it.
- **What is shared:** the Knowledge Packs that were installed when you started it, as they were then, and nothing else. One that you update, replace or remove meanwhile stops being shared, and the window or the command says so; start it again to share the new one. Your own documents, your chats and the AI model cannot be reached from these pages. AI-2 up to 0.39.0 let you add documents of your own to an installed Knowledge Pack; one that holds such documents is left out, and the command says so and how to change it.
- **When:** only while the window is open on that page or the command runs. It never starts by itself. Ctrl-C ends the command.
- **Narrowing a search:** the lists **Language** and **Category** beside the search box limit it to those Knowledge Packs, and the page of results keeps the choice. A list with only one possibility is left out. Knowledge Packs that are not in the catalog are under **Other Knowledge Packs**.
- **Finding a topic by its title:** from 0.43.0, **Find in titles** beside **Search** lists the topics whose title, or whose author's search terms, have the words you type, in the Knowledge Packs of the chosen language and category. The page of one Knowledge Pack has its **Contents** and a **Find in titles** of its own that stays in that Knowledge Pack. It uses no search model and does not wait behind other people's searches, and the page that says a search is waiting, or that many people are searching, offers it too. The list is the same as in the window on the computer.
- **Searching:** one search at a time, so that reading stays quick for everybody. When several people search, the page says how many searches come first and shows the result by itself. A question somebody already asked is answered at once.
- **On a tablet several people use:** the question, and the words typed into **Find in titles**, stay out of the page's address and title, so the browser's history does not show it. The computer forgets a result page after about ten minutes without use, or when sharing stops, but a browser may still show the question when someone goes back. Close the browser before handing the tablet to the next reader.

## Reading them over Gopher

Gopher is AI-2's own way to read and search the Knowledge Packs, in the AI-2 Gopher app and in any Gopher client. The computer holding the packs can answer for the others. On it:

```
ai-2 gopher --host 0.0.0.0
```

On any other machine, open `gopher://that-computer:7071/` in a text browser. AI-2 ships **w3m**, which speaks Gopher; lynx does too, and clients exist for phones. Nothing of AI-2 is needed on the asking side.

The menu offers, for each pack, a search item and a list of its documents. Type a question into the search item and the answer comes back as the passages themselves, each naming the document and page it came from, with the pack's license and attribution underneath. `gopher://that-computer:7071/1/knowledge` is a menu with one search across all the Knowledge Packs on that computer.

In the local chat, choose **Ask this collection**, select an indexed collection or Knowledge Pack, then enter your question. The result shows cited passages from that collection only, with a topic's short answer in place of a passage at the top of the topic, as in the chat. Open **Read the complete topic** to read the source, **Search again** to stay in the collection, or use Back to return to the conversation. A personal collection can be added with `ai-2 doc index --in lessons FILE`. The collection picker and its private document links are available only to the same local Linux account.

Over the network, only knowledge packs are served by default. Your own indexed documents stay on your machine unless you add `--all`, and the command says plainly what it is exposing. Chat answers only on the computer it runs on, because Gopher has no passwords or encryption. Other machines can read and search the Knowledge Packs, but they cannot reach the chat model.

## Where packs come from, and where yours goes

One place, the community catalog at [ProWoos-Devs/ai2-knowledge](https://github.com/ProWoos-Devs/ai2-knowledge). Its front page lists every pack with what is in it, who made it, its language, size, license and a download link. Packs are made by anyone: the three that come with AI-2 were made by the project, from recipes in that repository that anyone can read and rerun, and they sit in the catalog next to everyone else's.

Every entry is checked the same way before it is accepted: the file is downloaded, checked against its checksum, installed by AI-2 itself and compared with what the entry claims. Nobody verifies that a pack's contents are correct; each entry names who made the pack, and that is what you go by.

Each `ai-2` release carries a copy of the catalog inside the signed package, and `ai-2 knowledge install ID` resolves a name only against that copy, so what arrives is checked against a hash the package signature covers. A pack added to the catalog after your `ai-2` was released is listed by name from the next release on; until then, download its file from the catalog and run `ai-2 knowledge install FILE.ai2pack`.

To share a pack you made, that repository has a step-by-step guide, [CONTRIBUTING.md](https://github.com/ProWoos-Devs/ai2-knowledge/blob/main/CONTRIBUTING.md), which covers everything from a folder of text to a merged catalog entry, including building a pack on a machine that does not run AI-2. Two things matter most: the content must be something you may redistribute (public domain, CC0, CC BY or CC BY-SA, with the attribution line in the pack), and it must answer questions asked in ordinary words, which in testing meant writing topics as tasks rather than copying a reference manual.

## What packs are not

They do not teach the AI anything. The model on your computer is unchanged; the pack is searched, and `ai-2 doc ask` hands the passages found to the model with your question, while every search shows the passages themselves and asks no model. That is why an answer can name its source, and why a pack is as up to date as the day it was built, no more.

For that reason the packs that come with AI-2 avoid anything that goes stale: no prices, no populations, no security advice, no "who currently holds this office". A pack that sits on a machine for two years should still be right.
