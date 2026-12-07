# Pair the phone and turn on push (phase 4)

iPhone push works only for a PWA installed to the Home Screen, on iOS 16.4 or later, after the user taps a button that asks for permission. Android Chrome works the same way and also allows push from the browser tab.

Gate: `steer doctor --phase phone`. It stays `HUMAN` until the phone has subscribed and one push has been delivered.

## Handoff (chat text; Steer cannot reach the phone yet)

Send the human these steps with the real URL from phase 3:

1. Install the Tailscale app on the phone and sign in to the same tailnet (skip for Caddy or nginx).
2. On this computer run `! steer init --copy-token`. It copies the token to the clipboard and prints only its length. On macOS with Universal Clipboard the phone can paste it directly; otherwise open the token file yourself on this machine.
3. On the phone, open the Steer URL in Safari and paste the token on the sign-in page.
4. Tap Share → Add to Home Screen, then open Steer **from the new icon**.
5. Tap Enable notifications and allow the iOS prompt.

Then tell them the gate checks that the phone subscribed, and wait for "done".

## Prove the round trip

After the gate shows a subscription:
```bash
steer notice --subject "Steer push test" --body "Tap Got it if this reached your phone." --send
```
Ask the human to confirm the banner arrived and to tap Got it. Rerun the gate; `push.delivered` turns `PASS`.

From here on, every handoff is a `steer action` card (see the handoff protocol in `SKILL.md`).

## When it stays red

- No subscription: the app was opened in Safari, not from the Home Screen icon. Delete the icon, repeat steps 3 to 5.
- Subscribed but nothing arrives: Focus mode or notification settings for the Steer app on the phone; `py.cryptography` must pass in preflight; the `steer-sync` timer must be active (`doctor --phase service`).
- Sign-in loops: the token was pasted with extra characters; copy it again.
- Lost phone: rotate the token (`rm` the token file, `steer init`, restart the service) and pair again.
