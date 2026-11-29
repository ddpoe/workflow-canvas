/**
 * Labels drawn in the page for the docs screenshots (docs-builder-tour.ts,
 * docs-screenshots.ts).  Each label is an element added to the page before a
 * capture and carrying `data-tour-label`, so `clearLabels` removes it after;
 * nothing is drawn on a PNG afterwards.
 */
import type { Locator, Page } from '@playwright/test';

export type Box = { x: number; y: number; width: number; height: number };

/** The on-screen box of an element (the first one the locator finds). */
export async function box(target: Locator): Promise<Box> {
  const b = await target.first().boundingBox();
  if (!b) throw new Error(`Nothing on screen for ${target}`);
  return b;
}

/**
 * The on-screen box of an element's text, not of the element: a block
 * element is as wide as its container, so its box ends far right of its text.
 */
export async function textBox(target: Locator): Promise<Box> {
  await target.first().waitFor({ state: 'visible' });
  return target.first().evaluate(el => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const r = range.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height };
  });
}

/** Remove every label the helpers here added. */
export async function clearLabels(page: Page): Promise<void> {
  await page.evaluate(() => document.querySelectorAll('[data-tour-label]').forEach(e => e.remove()));
}

/**
 * Outline regions of the page and name each with a numbered tag.  `at` puts
 * the tag on the region's top or bottom edge, where it covers least.
 */
export async function fourPartLabels(
  page: Page,
  parts: Array<{ target: Locator; text: string; at: 'top' | 'bottom' }>,
): Promise<void> {
  const items = [];
  for (const [i, p] of parts.entries()) items.push({ box: await box(p.target), text: `${i + 1}  ${p.text}`, at: p.at });
  await page.evaluate(list => {
    for (const it of list) {
      const frame = document.createElement('div');
      frame.dataset.tourLabel = '1';
      frame.style.cssText = `position:fixed;z-index:99990;pointer-events:none;box-sizing:border-box;` +
        `left:${it.box.x + 3}px;top:${it.box.y + 3}px;width:${it.box.width - 6}px;height:${it.box.height - 6}px;` +
        `border:2px solid #fff;border-radius:8px;`;
      const tag = document.createElement('div');
      tag.textContent = it.text;
      tag.style.cssText = `position:absolute;left:50%;transform:translateX(-50%);${it.at}:10px;` +
        `background:#fff;color:#111;font:700 15px 'Segoe UI',sans-serif;white-space:pre;` +
        `padding:5px 14px;border-radius:14px;box-shadow:0 2px 10px rgba(0,0,0,.6);`;
      frame.appendChild(tag);
      document.body.appendChild(frame);
    }
  }, items);
}

export type CalloutBox = { box: Box; text: string; side: 'left' | 'right' };

/**
 * Name the parts of one element (`frame`): each label sits in the margin on
 * its side, with a white line to the part and a dot on the part.  Sizes
 * follow the scale `u`, so the labels stay in proportion to the element at
 * any zoom.  Returns the crop: the element plus the labels, the element in
 * the middle.
 */
export async function drawCallouts(page: Page, frame: Box, items: CalloutBox[], u: number): Promise<Box> {
  return page.evaluate(({ nodeBox, items, u }) => {
    let left = 0;
    let right = 0;
    for (const it of items) {
      const cy = it.box.y + it.box.height / 2;
      const label = document.createElement('div');
      label.dataset.tourLabel = '1';
      label.textContent = it.text;
      label.style.cssText = `position:fixed;z-index:99990;pointer-events:none;white-space:nowrap;color:#fff;` +
        `font:600 ${8.5 * u}px 'Segoe UI',sans-serif;line-height:${12 * u}px;top:${cy - 6 * u}px;`;
      const line = document.createElement('div');
      line.dataset.tourLabel = '1';
      const from = it.side === 'left' ? nodeBox.x - 12 * u : it.box.x + it.box.width + 2 * u;
      const to = it.side === 'left' ? it.box.x - 2 * u : nodeBox.x + nodeBox.width + 12 * u;
      line.style.cssText = `position:fixed;z-index:99990;pointer-events:none;background:#fff;` +
        `left:${from}px;width:${to - from}px;top:${cy - 0.5 * u}px;height:${Math.max(1, u)}px;`;
      const dot = document.createElement('div');
      dot.dataset.tourLabel = '1';
      const dotX = it.side === 'left' ? to : from;
      dot.style.cssText = `position:fixed;z-index:99990;pointer-events:none;background:#fff;border-radius:50%;` +
        `left:${dotX - 2 * u}px;top:${cy - 2 * u}px;width:${4 * u}px;height:${4 * u}px;`;
      document.body.append(line, dot, label);
      const w = label.getBoundingClientRect().width;
      if (it.side === 'left') {
        label.style.left = `${nodeBox.x - 16 * u - w}px`;
        left = Math.max(left, w);
      } else {
        label.style.left = `${nodeBox.x + nodeBox.width + 16 * u}px`;
        right = Math.max(right, w);
      }
    }
    // The same margin on both sides keeps the element centred in the figure.
    const margin = Math.max(left, right) + 26 * u;
    return {
      x: nodeBox.x - margin,
      y: nodeBox.y - 16 * u,
      width: nodeBox.width + 2 * margin,
      height: nodeBox.height + 32 * u,
    };
  }, { nodeBox: frame, items, u });
}

/**
 * Name items in a column to their right: for each, a white line from just
 * right of the item to `column`, a dot at the item's end of it, and at
 * `column` a tag in `fourPartLabels`' style, centred on the item's height.
 */
export async function sideLabels(page: Page, items: Array<{ box: Box; text: string }>, column: number): Promise<void> {
  await page.evaluate(({ items, column }) => {
    for (const it of items) {
      const cy = it.box.y + it.box.height / 2;
      const from = it.box.x + it.box.width + 6;
      const line = document.createElement('div');
      line.dataset.tourLabel = '1';
      line.style.cssText = `position:fixed;z-index:99990;pointer-events:none;background:#fff;` +
        `left:${from}px;width:${column - from}px;top:${cy - 1}px;height:2px;`;
      const dot = document.createElement('div');
      dot.dataset.tourLabel = '1';
      dot.style.cssText = `position:fixed;z-index:99990;pointer-events:none;background:#fff;border-radius:50%;` +
        `left:${from - 4}px;top:${cy - 4}px;width:8px;height:8px;`;
      const tag = document.createElement('div');
      tag.dataset.tourLabel = '1';
      tag.textContent = it.text;
      tag.style.cssText = `position:fixed;z-index:99990;pointer-events:none;left:${column}px;top:${cy}px;` +
        `transform:translateY(-50%);background:#fff;color:#111;font:700 15px 'Segoe UI',sans-serif;white-space:pre;` +
        `padding:5px 14px;border-radius:14px;box-shadow:0 2px 10px rgba(0,0,0,.6);`;
      document.body.append(line, dot, tag);
    }
  }, { items, column });
}
