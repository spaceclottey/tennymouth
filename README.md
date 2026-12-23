# Tennymouth

Draw 2D mouths on 3D characters in Blender, then make them talk.

I built it for [Human Access](https://humanaccess.tv), an animated show, so our animators could draw the exact mouth a pose needed instead of picking from a fixed set. It's named after Tenny, the character below.

![Tenny from Human Access with a drawn smile, next to the Tennymouth panel](images/panel.png)

- **Draw a mouth.** Drag an outline over the face. It gets smoothed, filled black, given a rounded rim, fitted to the surface of the face, and keyed on the current frame.
- **Make it talk.** Mark where a line of dialogue starts and stops. The add-on generates mouth flaps sized and tilted to match the mouth you drew, and keeps returning to that drawing so the expression survives the talking.

![Tenny's drawn smile, then four of the talking flaps generated from it](images/flaps.png)

## Install

Needs Blender 5.2 or newer.

1. Zip the `tennymouth` folder.
2. In Blender: Edit > Preferences > Add-ons > arrow menu > Install from Disk, and pick the zip.

The panel is in the 3D view's sidebar (`N`), under **Mouths**.

## Set up a character

1. Put the 3D cursor on the face where the mouth goes (`Shift` + right-click).
2. Select the face mesh, then shift-select the rig.
3. Click **Set up mouth on this rig**, and choose the head bone and which way the character faces.

This adds a `mouth` bone under the head. Move it to move every mouth.

If the rim looks too thin or thick for your character's size, change **Thickness** before drawing.

## Draw mouths

Face the character and click **Draw new mouth**, then drag an outline. For a shut mouth, press `C` and draw a line instead. `Esc` finishes.

Each drawing gets a numbered slot. Key **Mouth slot** to switch between them. Slot 0 is a blank face. Redrawing or smoothing a slot archives the old version instead of deleting it.

## Make them talk

1. Under **Talking shapes**, draw at least two open shapes, plus the closed line if you want m/p/b sounds. You do this once per character.
2. Go to the first talking frame and click **Talk ON**. Go to the first silent frame and click **Talk OFF**. Repeat for each phrase.
3. Click **Generate queued phrases**.

Phrases need at least six frames. Flaps follow the timing you mark, not the audio, so there's no phoneme matching. Your own mouth-slot keys are never changed, and generating a phrase again replaces its flaps.

## Linked characters

Draw the talking shapes in the character's own file, then link it into a shot and make a library override. Mouths and flaps you make in the shot are saved in the shot. If a character is going to be linked, don't generate flaps in its own file, because their slot numbers can clash with the ones made in shots.

## Tests

```bash
blender -b --factory-startup --python-exit-code 1 --python tests/test_tennymouth.py
```
