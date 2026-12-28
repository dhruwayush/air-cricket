# Air Cricket

A 3D night-match cricket batting game that runs in the browser. Bat with the keyboard, touch buttons, or your camera.

**Play:** https://dhruwayush.github.io/air-cricket/

## Controls

Aim with the arrow keys. The length of the ball decides front foot or back foot, so the same key plays a drive to a full ball and a punch or cut to a short one.

| Input | What it plays |
| --- | --- |
| `↑` or `Space` | Straight: straight drive, or back-foot punch |
| `↑` + `←` / `→` (together) | Drive: cover drive, on drive, back-foot drive |
| `←` / `→` | Square: square drive, cut, flick, pull (hook to a bouncer) |
| `↓` + `←` / `→` (together) | Fine: late cut, leg glance, glance off the hips |
| `↓` | Block: forward or back-foot defence |
| Hold `Shift` | In the air: lofted drives, slog, hook, upper cut, slog sweep |
| `Q` / `E` / `R` | Sweep (with `↓`: paddle sweep), reverse sweep, scoop over the keeper |
| `A` / `D` | Step across the crease |
| `M` | Show or hide the field map |
| `C` | Recentre camera tracking |
| `Esc` | Pause, and again to carry on |

**Pause** with `Esc` or the Menu button: the game freezes where it is, even with the ball in the air, and **Resume** (or `Esc`, or `Space`/`Enter`) carries on from that exact moment. Switching to another app or tab pauses it too. **New game** from the pause menu starts over.

Leave a bouncer and the batsman ducks under it. On touch screens the pad has the same 8 directions plus Loft, Sweep, Rev and Scoop.

### Camera modes

- **Camera · hand** uses MediaPipe hand tracking (loads from the internet the first time).
- **Camera · object as bat** tracks a brightly coloured object you hold. It needs no download.

Swipe flat left or right to play square, down and across to drive to that side, and straight down for a straight drive. A rising swipe hits it in the air, and a faster swipe hits harder. Push toward the camera to block. Drift sideways slowly to step across the crease.

The camera only works on an `https://` page, so play from the GitHub Pages link rather than a downloaded file.

## Android app

Every push to `main` builds an APK on GitHub Actions. Download the latest from
**Releases → Android APK (latest)** (`air-cricket.apk`), open it on your phone and allow installing from that source.

- The game, three.js and fonts are bundled, so it plays offline. Hand tracking still downloads its model the first time.
- The camera modes work in the app (Android asks for camera permission the first time).
- New builds install over the old one, no uninstall needed.

To build locally you need Node 22, JDK 21 and the Android SDK:

```sh
npm install
npm run apk      # -> android/app/build/outputs/apk/debug/app-debug.apk
```

`tools/prepare-www.mjs` copies `index.html` into `www/` and swaps the CDN scripts and Google Fonts for local copies; `npm run sync` copies that into `android/`.

## How it works

- **Three.js** renders the ground, players and ball.
- **Players are modelled and animated in Blender** by a script (`tools/players.py`): a padded, helmeted batsman and a capped fielder, both rigged with a skeleton. Shirts and trousers are sewn into one piece that bends at the joints, and `tools/player_textures.py` paints the maps in code: cloth folds, seams, pad canes, bat grain, scuffs and faces. Team-mates differ in height and skin tone.
  - Each body is one continuous, skinned mesh, so shoulders, elbows and knees bend smoothly. The batsman's kit has pads with vertical canes, a knee roll and straps round the back, a helmet with a steel grille, ear pieces and a stem guard, padded gloves with finger rolls, a shaped bat (bowed spine, thick edges, stickers, ribbed grip), spiked shoes and a numbered shirt with side panels. Fielders have short sleeves, hands with fingers, striped trousers and caps with hair underneath.
  - Ambient occlusion is baked into the vertex colours, so creases (under the peak, between the pad canes, round the gloves) are darker. Each player's colours are folded into four finishes (matte, satin, gloss and metal), so a player costs a few draw calls instead of twenty.
  - **Every stroke is worked out live, with inverse kinematics.** `STROKES` in `src/game.html` holds the key poses of 21 strokes (backlift, contact, follow-through and finish), and `BatRig` turns them into movement: feet, hips, shoulders, arms and bat each lead or lag the next, both hands stay on the handle, and the elbows and knees are solved to fit. The bat is steered to where the ball actually is, the batsman moves forward or back to the length and watches the ball, an off-centre hit twists the blade in the hands, and a mistimed one checks the follow-through. Stance, backlift, leave, duck and running are still clips made in Blender.
  - The model was built holding the bat back to front; `turnBat` in `src/game.html` turns it round when it loads. If `bat_parts` in `tools/players.py` is ever changed, remove it.
  - Fielders have idle, ready, run, catch, dive, pick-up, throw and a full bowling action. The keeper adds a squat and a take, and wears pads and gauntlets (a second mesh on the fielder skeleton).
- Each delivery is simulated ahead of time with gravity, air drag, bounce and the **Magnus effect**: the spin on the ball pushes it sideways, so outswingers and inswingers curve all the way down, and a spinner's ball dips and drifts before it turns. The bowler allows for it, so the ball still lands on the chosen length and line. The speed gun names the movement, and `SWING` sets how much there is at each level. Pace bowlers mix in yorkers and bouncers, and some overs follow a short-ball plan.
- **The line varies, so leaving is a real decision.** Bowlers aim at the stumps, the corridor just outside off, wide of off, and now and then down the leg side or past the wide guideline. Death bowlers go for wide yorkers. Leave a straight one and you can be bowled or LBW; chase a wide one and you're likely to edge it. Leave a ball well outside off and you get a "Good leave". Club bowlers are wilder than International ones.
- **Wides.** The wide guidelines are painted 0.89 m either side of middle stump. A ball you don't touch is a wide if it passes outside the guideline, down the leg side without hitting you, or over head height. It's 1 run and the ball is bowled again. Step across toward it (A / D) and it has to be further out to count as a wide. If you get bat on it, it's a legal ball.
- **No balls and free hits.** Sometimes the bowler's front foot lands over the popping crease. A red NO BALL badge appears the moment he lets go and the far crease turns red, so you know you can't be out and can swing freely. You get 1 run plus whatever you hit, the ball is bowled again, and that ball is a **free hit**: you can't be bowled, caught or LBW, and the captain can't change the field. A wide doesn't use up the free hit.
- **Bat on ball is a real collision.** The bat has a mass and a swing speed, the ball bounces off the face with a coefficient of restitution, and friction on the face puts spin on it. So:
  - faster bowling comes off the bat faster, and glances and late cuts use the bowler's pace;
  - the sweet spot matters: hit it off the toe or the splice and the ball comes off slower and lower;
  - the ball meeting the side of the blade is an edge, and its direction comes from the geometry, which is why outside edges fly to the slips and inside edges can go on to the stumps (played on);
  - a horizontal bat to a ball that bounces higher than expected gives a top edge;
  - lofted shots get backspin and carry further (Magnus lift), and drives with topspin kick on after they land;
  - timing turns the face: early goes to the leg side, late to the off side, and late on a drive sends it up.
- Your timing against the ball's arrival sets how cleanly you middle it.
- Fielders work out whether they can reach the ball in time to catch it, stop it, or chase it to the rope. Harder-hit balls are harder to stop, and sharp chances at slip or back at the bowler go down more often than skiers.
- **Dynamic fields.** There are 11 players: a keeper, the bowler and nine named fielders. The captain sets a field for pace or spin and for the situation: attacking with slips and close catchers after a wicket or when little is needed, boundary riders when you need a lot, a ring field to save the single, and a short-ball trap for bouncer overs. After you find a gap more than once, he moves someone there. No more than five fielders stand outside the 30-yard circle, which is marked on the grass.
- Fielders walk in with the bowler and jog to their new positions when the field changes. A field map in the corner shows where everyone is and where your last shot went.
- Low catches are taken crouching with hands together, high ones with the hands up. A dropped catch pops out of the hands, falls, and is picked up and thrown back.
- The ball collides with the batsman's animated pads, thighs, body and helmet and rebounds. LBW is decided like ball tracking: where it pitched, whether the impact was in line (or outside off with no shot offered), and whether it would have gone on to hit the stumps.
- Balls you leave or miss carry through to the keeper's gloves.
- **Floodlit look.** Physically based materials with filmic tone mapping. The willow has grain, a rougher face and ball marks, the leather ball has creases, six rows of raised stitching and a gold stamp, and the mown grass leans different ways in each stripe. On High, beams from the four towers are traced through drifting mist, and players and stands block them. The floodlight tower behind the striker casts real shadows across the pitch from the batsmen, bowler, keeper and stumps, and the helmet, bat and grille reflect the lit stadium. A second shadow map from the opposite tower follows the play, so the fielder chasing the ball casts one too; everyone else gets soft shadows from each tower. The grass has close-up blade detail on top of soft mown stripes, patchy growth, worn run-ups and the older strips of the square, the pitch has cracks, footmarks and relief, and the white ball has a stitched seam that spins in flight.
- **A living stadium, built in code.** A trussed roof with light strips, a giant screen with the live score, and a water garden either side of the sightscreen: waterfalls and pools with ripples, reflections of the floodlights and fountains that jump for a boundary. There are 44,445 spectators, all drawn on the GPU as instances: small 3D figures in the front rows and simpler ones behind, in 16 blocks so the ones out of view are skipped. Sponsor boards for made-up brands ring the upper tier and the front wall. The ground's lights turn gold for a six, blue for a four and red for a wicket, and the stumps and bails light up when they're broken.
- **Effects.** Dust where the ball pitches, dew and grass where it lands or a fielder dives, splinters from the stumps, confetti and fireworks for a six or a win. Lamps, screens and LEDs are brighter than white, so they bloom, and a light colour grade finishes the picture. With reduced motion set on your device there are far fewer particles.
- **A broadcast finish.** The ball that settles a chase cuts to a side-on close-up in slow motion with the background out of focus. Then the camera goes low round the batsman, arms up or leaning on the bat, and pulls back over the ground with the result on screen before the scorecard. Any key or tap skips it, and reduced motion turns off the slow-motion cut. In play, only the far stands soften.
- **The edge of the ground.** The boundary is a padded cushion in sponsor panels, its inner edge on the line. Ten metres behind it a ring of LED boards cycles through ads and lights up for fours, sixes, wickets and free hits; get close and you can see the diodes. Black sightscreens stand at both ends (the boards in front of them stay dark), there's a walkway and a low wall in front of the stands, and the four floodlight towers carry grids of lamps on catwalk frames.
- **A living crowd.** The stands fill two tiers with stairways, in team colours, and are lit only by the floodlights' spill so the eye stays on the pitch. The crowd jumps with excitement, does a Mexican wave after a six, and fills with camera flashes on big moments, while flags wave along the front rows.
- **Stadium sound, all synthesised in the browser with no audio files.** A murmuring crowd builds as the bowler runs in and hushes at the moment of delivery. It oohs at a play-and-miss, rises as a skier hangs in the air, groans at a dropped catch and roars for sixes and wickets, with applause, whistles, dhol drums and horns. The bat sounds different off the middle, the toe and the edge, and there are footsteps, bounces, pads, helmet knocks, stumps and gloves. Use the Sound button to mute.
- **Commentary** in English or Hindi (or off, in the menu). The umpire calls no balls and wides, the fielders appeal for LBW, and a two-voice commentary box reacts to fours, sixes, wickets, drops, good leaves, free hits, the last ball and the result. Every line is in `tools/voice_lines.py`, recorded with Microsoft Edge's Indian English and Hindi neural voices (Prabhat and Neerja, Madhur and Swara) and embedded in the page, so it works the same in the browser and the Android app. If a clip is ever missing, the device's own speech voice reads that line instead.
- **Built for phones.** The timing meter is a slim vertical gauge on the left edge. On touch screens the view is framed in the space above the controls. Turn the phone sideways and the buttons split into a cluster under each thumb, leaving the pitch clear. In both, the keeper and slips fade while they stand in front of the lens. **Graphics** in the menu is Auto, High or Fast: Fast drops the shadows, bloom and 3D spectators and draws fewer pixels. Auto works down six steps until play is smooth, first drawing fewer pixels and fewer 3D spectators, then swapping the traced beams for simple cones, then dropping bloom and the 3D crowd, then the shadows. It measures while the menu is up, changes only between balls during an innings, and remembers the result; phones start one step down. Choose Auto again to measure afresh.
- The batsmen run between the wickets, and fielders pick up and throw back.
- A perfectly timed shot gets a short hit-stop, a slow-motion moment and camera shake. On Club level the spot where the ball will pitch is shown as it is bowled.
- All input goes through `requestShot(direction)` and `setGuard(position)`, so new controllers can plug in without touching game logic.

## Modes

- **Daily challenge.** A new chase every day at midnight, and everyone in the world faces the same deliveries. The day's date seeds the random number generator, so every ball's line, length, pace, swing and spin, each over's bowler and the captain's plan come out identically on every device. The level is fixed at Pro. Only your first go counts: it's saved after every ball, so a new game or a reload carries on from your last ball (one already on its way when you left counts as a dot). The result is kept with your winning streak, and later goes are practice. **Share result** copies (or on a phone, shares) your score and a ball-by-ball line like `4 1 . 6 W 2 | 4 wd 1 nb4 6 .` (`wd` is a wide, `nb4` a no ball you hit for four). A wide or no ball is bowled again from the same seed, so everyone who got one faces the same extra ball too.
- **Chase 36** off 2 overs with 3 wickets.
- **Random chase.** A random target (6 to 24 balls, 1 to 3 wickets, and a bowling attack of pace, spin, mixed or death bowling) with a replay code. Replay the same code, or give it to a friend, and you both face the same balls if you play the same level. Type a code in the menu, or open a link like `?chase=1234&level=pro`; **Challenge a friend** on the scorecard shares one.
- **Super Over.** Six balls, two wickets, against a death-bowling attack of yorkers, bouncers and slower balls, with the field back. The opposition's score is set first; tie it and you go to another Super Over.
- **Free nets** with no target.
- Three bowling levels: Club, Pro, International. Going up a level means faster bowling, a smaller window for perfect timing, and fielders who run faster and drop less.
- **Hitting in the air is a choice, not a cheat.** A lofted shot needs the right ball and good timing: a yorker can't be got under, a short ball comes off high on the bat, and a mistimed one loses its distance and gets caught. Along the ground, perfect timing steers the ball into the nearest gap. Keep scoring in one place and the captain puts someone there. The numbers are in `BAL`, `LEVELS` and `SHOTS` in `src/game.html`.
- Right- or left-handed batting

Your settings, daily results, streak and wins in each mode are kept in the browser (`localStorage`).

## Working on it

| Path | What it is |
| --- | --- |
| `src/game.html` | The game source |
| `tools/players.py` | Builds, rigs and animates the players in Blender and exports `tools/build/*.glb` |
| `tools/player_textures.py` | Paints the players' colour, relief and finish maps for `players.py` |
| `tools/build_page.py` | Embeds the models and commentary into `src/game.html` and writes `index.html` |
| `tools/voice_lines.py` | Every commentary line, and a script that records them with Edge's neural voices |
| `sounds/voice/<group>/<id>.mp3` | Recorded commentary clips, embedded by `build_page.py` |

```sh
pip install bpy==4.2.0 pillow     # Blender as a Python module (Python 3.11)
python3 tools/players.py           # rebuild the players -> tools/build/ (bakes with Cycles; add `export fielder` for just one)
python3 tools/players.py rest      # quick still renders of both players (add --ao to bake)
python3 tools/players.py bat pull,cut 0.167,0.45   # render preview frames to tools/preview/
python3 tools/build_page.py        # rebuild index.html
```

### Recording the commentary

The clips are made with [edge-tts](https://github.com/rany2/edge-tts), which needs an internet connection to Microsoft's speech service:

```sh
pip install edge-tts
python tools/voice_lines.py        # -> air-cricket-voices.zip (common/, en/, hi/)
unzip air-cricket-voices.zip -d sounds/voice && python3 tools/build_page.py
```

On an Android phone, the same works in Termux: `pkg install python`, `pip install edge-tts`, `termux-setup-storage`, then download and run the script; the zip is copied to Downloads.
