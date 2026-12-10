# The Fine Conference App

The Fine Conference App is a free, lightweight planner that can replace clunky conference apps. A conference's entire program becomes one interactive webpage—there is nothing to install and no login. You can use it on a phone or a computer, and you can copy your saved schedule between them using a sync code. See it in action [here](https://htmlpreview.github.io/?https://github.com/burghoff/fine_conference_app/blob/main/conferences/test2026/test2026_app.html)! 

<table>
  <tr>
    <td align="center"><img src="scripts/docs/desktop.png" height="280" alt="Desktop layout"></td>
    <td align="center"><img src="scripts/docs/mobile.png" height="280" alt="Mobile layout"></td>
  </tr>
  <tr>
    <td align="center">Desktop view</td>
    <td align="center">Mobile view</td>
  </tr>
</table>

## Why

Conference organizers often ship a large app that requires an install, an account, and a network connection just to browse a program. This is somewhat excessive if all you want to do is decide which talks to attend. The Fine Conference App takes program data you already have access to and puts it in a single interactive HTML file, allowing you to browse the conference without installing anything. Organizers can also host that file on an existing web server and give attendees a free planner, without any bloat.

## Features

- **One file.** Everything needed to run the app is included in `conference_app.html`, including the program itself. No external scripts or fonts need to be downloaded, and the app makes no network calls. Once you have the file, the conference Wi-Fi is irrelevant.
- **Your schedule.** Add the sessions you want to attend to *My Schedule*, or pick individual talks if only part of a session interests you. You can also save notes on each talk, which can be exported.
- **Browsing and search.** You can browse by session or by talk using separate tabs. Search covers the full text, including abstracts. Authors and affiliations are searchable as well.
- **Filters.** If you are only attending on certain days, you can restrict the program to those days. You can also select which types of sessions and talks to show, or hide anything that has already finished.
- **Storage and sync.** The schedule is stored in your browser, along with your notes and preferences. If you would like to send it to another device, just copy the sync code and share it to your other device. 
- **Phone and desktop layouts.** On a wide screen, you can keep your schedule open next to the program and adjust its width. On a phone, your schedule gets its own tab instead.

## Usage

Download the builder for your system from the [latest release](https://github.com/burghoff/fine_conference_app/releases/latest), unpack it, and open *Fine Conference App Builder*. Nothing needs to be installed. (On macOS, use the install line in the release notes instead of downloading with a browser.)

Select your conference and press **Build**. This downloads the program, processes it, and builds the app. Then press **Open app**.

If you have Python, you can skip the download: `python scripts/make_app_gui.py` opens the same window, and `python scripts/make_app.py <conference_name>` builds from the command line.

The app is a single file, `<conference_name>_app.html`. You can put it on a static web server, or send the file itself to attendees if you are organizing the conference. In either case, this is the only file you need to distribute.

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

The processor reads the downloaded files and converts them into `conference_data.json`, without accessing the network. The required format is described in [`scripts/docs/CONFERENCE_JSON.md`](scripts/docs/CONFERENCE_JSON.md). The builder reads this JSON, not the original source files. As long as your processor produces the required structure, the builder can handle your conference without modification. The processor should also clean up the data and fill in missing information where possible. For example:

- recovering the full names of authors and speakers
- deciding what type each session and talk is
- attaching presiders (and other metadata)
- normalizing affiliations

## Requirements

You need Python 3 for the build pipeline, unless you use the builder package, which carries its own. You also need a modern web browser to open the built app. Python is only needed to create the HTML app; once you have that, that is all you need.

## License and Copyright

MIT licensed. Conference content belongs to its respective owners, and you are responsible for ensuring that your use and sharing comply with applicable copyright law and the source's terms. Note that a built app contains the program data—you must have the right to share it to distribute the HTML. This repository never contains built apps.

Conference names are used for identification only. Unless explicitly stated otherwise, this project is not affiliated with or endorsed by the organizers, publishers, sponsors, or societies involved.
