import { useRouter, type RouteLocationNormalizedLoaded } from 'vue-router';

function hasDetail(route: RouteLocationNormalizedLoaded) {
  return route.name === 'gallery-post' || Boolean(route.query.photo || route.query.post);
}

export function detailEntryState(route: RouteLocationNormalizedLoaded) {
  const state = window.history.state;
  return { detailRoot: hasDetail(route) && typeof state?.detailRoot === 'number' ? state.detailRoot : state?.position };
}

export function useDetailNavigation() {
  const router = useRouter();
  function dismissDirectLink() {
    const route = router.currentRoute.value;
    const { photo, post, source, ...query } = route.query;
    return router.replace({ path: route.name === 'gallery-post' ? '/' : route.path, query, hash: route.hash, state: { detailRoot: null } });
  }
  function goBack(all = false) {
    const state = window.history.state;
    const distance = typeof state?.detailRoot === 'number' ? state.position - state.detailRoot : 0;
    if (!(distance > 0)) return dismissDirectLink();
    if (all) {
      const remove = router.afterEach((to, _, failure) => {
        remove();
        if (!failure && hasDetail(to)) void dismissDirectLink();
      });
    }
    router.go(all ? -distance : -1);
  }
  return { back: () => goBack(), closeAll: () => goBack(true) };
}
