import { createPinia } from 'pinia';
import { mount } from '@vue/test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import ThemePicker from '../src/app/ThemePicker.vue';

afterEach(() => vi.unstubAllGlobals());

it.each([
  ['iPhone Mobile', 5, 'smartphone'],
  ['Android Mobile', 5, 'smartphone'],
  ['iPad', 5, 'tablet'],
  ['Macintosh', 5, 'tablet'],
  ['Android', 5, 'tablet'],
  ['Macintosh', 0, 'monitor'],
])('uses the system theme icon for %s with %i touch points', (userAgent, maxTouchPoints, glyph) => {
  vi.stubGlobal('navigator', { userAgent, maxTouchPoints });
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {} }));
  const picker = mount(ThemePicker, { global: { plugins: [createPinia()] } });
  expect(picker.get('button').find(`.lucide-${glyph}`).exists()).toBe(true);
  picker.unmount();
});
