// Pure tests opt into the Node environment with a file directive.
if (typeof document !== 'undefined') {
  await import('@testing-library/jest-dom/vitest')

  // Headless UI libraries (cmdk, Radix) call these during layout effects.
  Element.prototype.scrollIntoView ??= () => {}
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
}
