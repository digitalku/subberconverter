# SubberConverter

Turn videos into small audio files for
[Subber](https://github.com/digitalku/subber), a local web app that makes
subtitles from audio. SubberConverter takes the audio out of a video and writes
a `.subber.flac` file ready to upload to Subber. The video itself stays on your
computer.

![Files with their audio tracks](docs/screenshots/files.png)

- Convert several videos in one go. Drop them on the window, or open them.
- Choose the audio language once for all files, or the tracks of each file.
- Takes the center channel of surround sound, where the dialogue is.
- Keeps the audio in step with the video, so the subtitles are too.
- A source quality option, for vocal separation in Subber.
- A command line, for scripts.

## Install

SubberConverter is a Flatpak from the Digitalku remote. If your distribution
has no Flatpak yet, see [flatpak.org/setup](https://flatpak.org/setup/). Then:

```sh
flatpak install https://flatpak.digitalku.com/com.digitalku.subberconverter.flatpakref
```

Open it from your applications, or with:

```sh
flatpak run com.digitalku.subberconverter
```

Nothing else is needed: Python, GTK and ffmpeg come with the GNOME runtime,
which Flatpak downloads from Flathub if you do not have it yet.

Update it from your software centre, or with
`flatpak update com.digitalku.subberconverter`. Remove it with
`flatpak uninstall com.digitalku.subberconverter`.

### Subber

SubberConverter is only the companion. Subber makes the subtitles, and is
installed separately, from
[github.com/digitalku/subber](https://github.com/digitalku/subber).

## Use

1. Add your videos and check the track of each one.
2. Press **Convert**. `My Film.mkv` becomes `My Film.subber.flac`, next to the
   video unless you choose another folder.
3. Open Subber and upload the `.subber.flac` file.

![Converted files, ready for Subber](docs/screenshots/done.png)

### Command line

```sh
flatpak run --command=subberconverter-cli com.digitalku.subberconverter film.mkv
```

| Option | Does |
| --- | --- |
| `--list` | Lists the audio tracks and converts nothing |
| `--language kor` | Picks the track in this language when there is one |
| `--track 2` | Picks a track by its index; repeat it for several |
| `--channels downmix` | `center`, `downmix`, `left` or `right` |
| `--mode source` | Source quality instead of 16 kHz mono |
| `--output-dir FOLDER` | Writes there instead of next to each video |
| `--overwrite` | Replaces existing files without asking |

## Development

Python, GTK 4 and libadwaita, with ffmpeg doing the media work. There are no
pip packages and nothing to build. On Ubuntu:

```sh
sudo apt install python3-gi gir1.2-adw-1 ffmpeg
git clone https://github.com/digitalku/subberconverter.git
cd subberconverter
bin/subberconverter                          # the window
bin/subberconverter-cli film.mkv             # the command line
python3 -m unittest discover -s tests        # the tests; they make their own media
```

| Path | Holds |
| --- | --- |
| `subberconverter/core.py` | Track pick, timeline offset, ffmpeg command, tags, validation |
| `subberconverter/cli.py`, `gui.py` | The command line and the window |
| `packaging/flatpak/` | `build-release.sh` builds a tagged release and installs nothing; `build-local.sh` builds and installs the working tree |
| `packaging/make-icons.py` | Renders the icons from the SVGs in `data/icons/` |
| `packaging/screenshots.py` | Takes the screenshots in `docs/screenshots/` |

The output format is a contract with Subber, specified in
[`docs/subberconverter-spec.md`](https://github.com/digitalku/subber/blob/main/docs/subberconverter-spec.md)
in Subber's repository.

## License

[GPL-3.0-or-later](LICENSE)
