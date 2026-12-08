export function nativeKeyAction(event: KeyboardEvent) {
  return (event.key === ' ' || event.key === 'Enter') && event.target instanceof Element &&
    !!event.target.closest('button, a[href], summary, [role="button"], [role="tab"]');
}
