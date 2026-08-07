import { readFile } from "node:fs/promises";
import path from "node:path";
import { JSDOM } from "jsdom";

const DOM_GLOBALS = [
  "window", "document", "location", "HTMLElement", "HTMLFormElement", "HTMLInputElement",
  "HTMLSelectElement", "HTMLTextAreaElement", "HTMLButtonElement", "HTMLOptionElement",
  "Event", "File", "FileList", "DataTransfer",
] as const;

export async function fixture(name: string): Promise<string> {
  return readFile(path.join(process.cwd(), "tests/fixtures/autofill", name), "utf8");
}

export async function extensionFixture(name: string): Promise<string> {
  return readFile(path.join(process.cwd(), "extension/tests/fixtures", name), "utf8");
}

export async function withDom<T>(
  html: string,
  url: string,
  callback: (dom: JSDOM) => Promise<T> | T,
): Promise<T> {
  const dom = new JSDOM(html, { url, pretendToBeVisual: true });
  const originals = new Map<string, PropertyDescriptor | undefined>();
  for (const name of DOM_GLOBALS) {
    originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    const value = name === "window" ? dom.window : dom.window[name as keyof Window];
    if (value !== undefined) Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  }
  try {
    return await callback(dom);
  } finally {
    for (const [name, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
    dom.window.close();
  }
}
