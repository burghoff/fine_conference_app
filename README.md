# The Fine Conference App

The Fine Conference App is a free, lightweight planner that can replace clunky conference apps. A conference's entire program becomes one interactive webpage—there is nothing to install, and nobody asks you to log in. You can use it on a phone or a computer, and copy your saved schedule between them using a sync code. See it in action [here](https://htmlpreview.github.io/?https://github.com/burghoff/fine_conference_app/blob/main/conferences/test2026/test2026_app.html)! 

<table>
  <tr>
    <td align="center"><img src="docs/desktop.png" height="280" alt="Desktop layout"></td>
    <td align="center"><img src="docs/mobile.png" height="280" alt="Mobile layout"></td>
  </tr>
  <tr>
    <td align="center">Desktop view</td>
    <td align="center">Mobile view</td>
  </tr>
</table>

## Why

Conference organizers often ship a large app that requires an install, an account, and a network connection just to browse a program you could read on a single modern page. Unfortunately, all of this is somewhat excessive if you just want to decide which talks to attend. The Fine Conference App takes program data you already have access to and puts it in a single HTML file, allowing you to browse the conference without installing anything. Organizers can also host that file on an existing web server and give attendees a free planner. There is very little reason to make this complicated.

## Features

- **One file.** Everything needed to run the app is included in `conference_app.html`, including the program itself. No external scripts or fonts need to be downloaded, and the app makes no network calls. In other words, once you have the file, conference Wi-Fi is irrelevant.
- **Your own schedule.** Add the sessions you want to attend to *My Schedule*, or pick individual talks if only part of a session interests you. You can also save notes on each talk.
- **Browsing and search.** You can browse by session or by talk using separate tabs. Search covers the full text, including abstracts—particularly useful when you remember a phrase from a talk but have forgotten its title. Authors and affiliations are searchable as well.
- **Filters.** If you are only attending on certain days, you can restrict the program to those days. You can also select which types of sessions and talks to show, or hide anything that has already finished.
- **Storage and sync.** The schedule is stored in your browser, along with your notes and preferences. If you would like to send it to another device, just copy the sync code and share it to your other device. 
- **Phone and desktop layouts.** On a sufficiently wide screen, you can keep Me open next to the program and adjust its width. A phone has considerably less room, so Me gets its own tab instead. The four tabs—Sessions, Talks, Search, and Me—sit at the bottom.

## Usage

If your conference already has a subdirectory in `conferences/`, building its app requires just a single command from the root directory:

```bash
python make_app.py <conference_name>
```

That's all that's needed for any conference that's already set up. The command will download any needed program files and put them in `data/` (if needed), run the processor to produce `conference_data.json`, and run the builder to produce the HTML app.

Open the resulting `<conference_name>_app.html` in your browser. You can also put it on a static web server, or send the file itself to attendees if you are organizing the conference. In either case, this is the only file you need to distribute.

If your conference does **not** yet have a subdirectory, it will need to be set up first. See [Curation: Adding a new conference](#curation-adding-a-new-conference) below.

## Curation: Adding a new conference

If your conference doesn't have a subdirectory yet, you will need to create one. This is called curation, and you are credited for curating the conference in the generated app.

A curated conference consists of two scripts:

1. **A downloader** (`fetch_program_<conf>.py`), which gets hold of the program data
2. **A processor** (`process_program_<conf>.py`), which converts that data into something the app can read

Curation only has to be done once. After that, anyone who has access to the program data can run the two scripts and get the app. If you would like to use AI to assist with curation, an AGENTS.md file is available. 

### Downloader

The downloader is responsible for getting the conference's raw source material onto disk and saving it into the subdirectory's `data/` directory. This is the only script that should use the network.

There is no prescribed way to get the files, since conferences distribute their programs in different ways. You may even find it easier to download them by hand. That is fine too; just put them in `data/`, where the processor expects to find them.

### Processor

The processor reads the downloaded files and converts them into `conference_data.json`, without accessing the network. The required format is described in [`docs/CONFERENCE_JSON.md`](docs/CONFERENCE_JSON.md). The builder reads this JSON, not the original source files. As long as your processor produces the required structure, the builder can handle your conference without modification. The processor should also clean up the data and fill in missing information where possible. For example:

- recovering the full names of authors and speakers
- deciding what type each session and talk is
- attaching presiders (and other metadata)
- normalizing affiliations

## Requirements

You need Python 3 for the build pipeline and a modern web browser to open the built app. Python is only needed to create the HTML app; once you have made the app, that is all you need.

## License and Copyright

MIT licensed. Conference content belongs to its respective owners, and you are responsible for ensuring that your use and sharing comply with applicable copyright law and the source's terms. Keep any copyright notices intact. Note that a built app contains the program data too—check that you have the right to share it before distributing the HTML.

Conference names and logos are used for identification only. Unless explicitly stated otherwise, this project is not affiliated with or endorsed by the organizers, publishers, sponsors, or societies involved.
