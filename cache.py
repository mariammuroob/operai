"""Small optional quote cache. Decisions and approvals are never cached."""


class QuoteCache:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self._entries = {}
        self.hits = 0
        self.misses = 0

    def get_quotes(self, product_id, fetcher):
        current = fetcher(product_id)
        if not self.enabled:
            self.misses += 1
            return current
        signature = tuple(sorted((q.quote_version, q.unit_price, q.available_quantity, q.supplier_approved, q.supplier_id) for q in current))
        entry = self._entries.get(product_id)
        if entry and entry[0] == signature:
            self.hits += 1
            return entry[1]
        self.misses += 1
        self._entries[product_id] = (signature, current)
        return current

    def stats(self):
        total = self.hits + self.misses
        return {"cache_hits": self.hits, "cache_misses": self.misses, "cache_hit_rate": self.hits / total if total else 0.0}

    def clear(self):
        self._entries.clear()
