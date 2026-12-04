# Piano samples

One recording per piano key, named by MIDI number (`21.mp3` = A0, `60.mp3` = middle C,
`108.mp3` = C8). `static/js/audio.js` plays them for every note VoxScore sounds.

- **Source:** the acoustic grand piano from the **FatBoy** soundfont (https://fatboy.site),
  rendered to MP3 by Benjamin Gleitzman's
  [midi-js-soundfonts](https://github.com/gleitz/midi-js-soundfonts).
- **License:** [Creative Commons Attribution-ShareAlike 3.0](https://creativecommons.org/licenses/by-sa/3.0/).
  These sample files may be shared and changed with credit; changed versions of the samples
  must use the same license. The license covers these audio files only, not VoxScore's code.
- Files are unmodified copies. Loudness differences between keys are evened out at playback
  time (the `GAIN` table in `audio.js`), not by re-encoding.
