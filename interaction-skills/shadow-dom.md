# Shadow DOM

Focus on recursive `shadowRoot` traversal, and note when coordinate clicking is simpler than piercing deeply nested component trees.

## Cloudflare Turnstile

Managed Turnstile checkbox flows usually sit behind cross-origin iframes and closed shadow roots. Do not patch `attachShadow` or rely on `FakeShadowRoot` first; those paths are detectable.

Use the core helper first:

```python
click_cloudflare_turnstile()
```

It tabs until the Turnstile widget has focus, then sends a raw CDP Space key event. This matches cases where coordinate clicks and ordinary `press_key(" ")` do not activate the checkbox.
