# How the demo video is made

GitHub Actions builds the video ([demo-video.yml](../.github/workflows/demo-video.yml)), so it can be made again whenever
the results change. Nothing is filmed by hand.

| Step | What happens | Where |
|---|---|---|
| Check | Every number in the script is compared with the recorded runs. A wrong one stops the build | [facts.py](facts.py) |
| Speak | An open text-to-speech model, [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), reads the script | [narration.yaml](narration.yaml), [narrate.py](narrate.py) |
| Draw | A browser draws each frame from the timing of the spoken sentences | [stage.html](stage.html), [stage.js](stage.js), [render.mjs](render.mjs) |
| Join | Picture, voice, captions and a quiet background chord become one file | [assemble.py](assemble.py) |

## What is real and what is not
- **Real:** both charts, the numbers beside them, the alert and its text, the refused drafts, and all times in the table.
  They come from [the first run](https://github.com/mohammedusamakazi/smokebell/actions/runs/53134774697), when nobody was
  told, and [the live proof](https://github.com/mohammedusamakazi/smokebell/actions/runs/53163118628).
- **Example:** the invoice and its amounts.
- **Shortened:** waiting time. The two charts play 46 and 21 minutes in seconds.
- **The refused drafts were for the other two failures.** The draft for this one passed the first time.
- **The voice is computer-made.**

## Change it
Edit `narration.yaml` for the words and `stage.html` for the pictures. In `stage.html`, `data-in="2+0.4"` means 0.4 seconds
after the scene's second sentence starts. Open a pull request, and the workflow attaches the new video to its run.
