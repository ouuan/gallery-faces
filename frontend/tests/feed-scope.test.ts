import { expect, it } from 'vitest';
import { describeScope, importScopePlatforms, type FeedScope } from '../src/admin/feeds/feed-scope';

it.each<[Partial<FeedScope> | undefined, string]>([
  [{ retweets: false, quoted: false }, '不含转推、引用'],
  [{ stories: true, tagged: true, reposts: false }, '包含快拍、tagged，不含转发'],
  [{ stories: false, tagged: true }, '包含tagged，不含快拍'],
  [{}, ''],
  [undefined, ''],
])('describes only recorded feed options: %o', (scope, expected) => {
  expect(describeScope(scope)).toBe(expected);
});

it('activates only account and list targets', () => {
  expect(importScopePlatforms(['https://www.twitter.com/i/lists/123/?s=20', 'https://www.instagram.com/alice.b/'])).toEqual(new Set(['x', 'instagram']));
  expect(importScopePlatforms(['https://x.com/alice'])).toEqual(new Set(['x']));
  expect(importScopePlatforms(['invalid', 'https://instagram.com/p/abc', 'https://x.com/user/status/123',
    'https://x.com/user/media', 'https://instagram.com/alice/posts', 'https://instagram.com/explore',
    'https://x.com/search', 'https://x.com/i/lists/abc', 'https://other.example/alice'])).toEqual(new Set());
});
