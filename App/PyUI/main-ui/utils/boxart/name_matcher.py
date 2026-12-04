"""Shared game-title normalization and matching for boxart and ScreenScraper."""

import re
from collections.abc import Set
from typing import Optional


class GameNameMatcher:
    ABBREVIATIONS = {
        "dq": "dragon quest", "ff": "final fantasy", "zelda": "legend of zelda",
        "tloz": "legend of zelda", "mario": "super mario", "smb": "super mario bros",
        "smw": "super mario world", "sf": "street fighter", "mk": "mortal kombat",
        "dk": "donkey kong", "dkc": "donkey kong country", "cv": "castlevania",
        "mm": "mega man", "dr": "doctor", "st": "saint", "mr": "mister",
    }
    NUM_TO_ROMAN = {
        "1": "i", "2": "ii", "3": "iii", "4": "iv", "5": "v",
        "6": "vi", "7": "vii", "8": "viii", "9": "ix", "10": "x",
    }
    STOPWORDS = {"and", "the", "of", "in", "is", "a", "an"}

    def __init__(self, preferred_region=None):
        self.preferred_region = preferred_region

    @staticmethod
    def normalize_name(value: str) -> str:
        """Remove (...) and [...] tags and normalize spaces and separators."""
        value = re.sub(r"\([^)]*\)", "", value)
        value = re.sub(r"\[[^\]]*\]", "", value)
        value = re.sub(r"[\s\-_,]+", " ", value)
        return value.strip()

    def preprocess_token(self, token: str) -> str:
        token = token.lower()
        if token in self.ABBREVIATIONS:
            return self.ABBREVIATIONS[token]
        return self.NUM_TO_ROMAN.get(token, token)

    @staticmethod
    def edit_distance(a: str, b: str) -> int:
        previous = list(range(len(b) + 1))
        current = [0] * (len(b) + 1)
        for i in range(1, len(a) + 1):
            current[0] = i
            for j in range(1, len(b) + 1):
                cost = 0 if a[i - 1] == b[j - 1] else 1
                current[j] = min(previous[j] + 1, current[j - 1] + 1,
                                 previous[j - 1] + cost)
            previous, current = current, previous
        return previous[len(b)]

    @classmethod
    def tokens_match(cls, a: str, b: str) -> bool:
        if a == b:
            return True
        if a in b or b in a:
            if min(len(a), len(b)) >= 3:
                return True
        min_len, max_len = min(len(a), len(b)), max(len(a), len(b))
        return 4 <= min_len <= 8 and max_len - min_len <= 2 and cls.edit_distance(a, b) <= 1

    @staticmethod
    def split_long_token(token: str) -> Set[str]:
        token = token.lower()
        if len(token) < 6 or " " in token:
            return {token}
        middle = len(token) // 2
        return {token, token[:middle], token[middle:]}

    def tokenize(self, value: str) -> Set[str]:
        value = value.replace("[_-]", " ").lower()
        value = re.sub(r"[^\w\s]+", " ", value)
        tokens = set()
        for token in value.split():
            if token in self.STOPWORDS:
                continue
            tokens.update(self.split_long_token(self.preprocess_token(token)))
        return tokens

    def weighted_similarity(self, target_tokens: Set[str], candidate_tokens: Set[str]) -> float:
        if not target_tokens or not candidate_tokens:
            return 0.0
        matched = set()
        for target in target_tokens:
            for candidate in candidate_tokens:
                if self.tokens_match(target, candidate):
                    matched.add(target)
                    break
        coverage = len(matched) / len(target_tokens)
        missing_penalty = sum(0.0 if token == "i" else 0.25
                              for token in target_tokens - matched)
        extra_penalty = max(len(candidate_tokens) - len(target_tokens), 0) * 0.05
        return max(coverage - missing_penalty - extra_penalty, 0.0)

    def find_best_match(self, target: str, candidates: list[str],
                        cached_tokens=None) -> Optional[str]:
        """Same exact/fuzzy scoring and tie-breakers historically used by boxart."""
        if not candidates:
            return None
        normalized_target = self.normalize_name(target)
        target_lower = normalized_target.lower()

        for candidate in candidates:
            candidate_name = candidate.replace(".png", "")
            if target_lower == self.normalize_name(candidate_name).lower():
                return candidate

        target_tokens = self.tokenize(normalized_target)
        first_letter = target_lower[0] if target_lower else ""
        same_letter = [
            candidate for candidate in candidates
            if candidate and candidate.lower()[0] == first_letter
        ]
        best_score = 0.0
        best_candidates = []
        for candidate in same_letter:
            candidate_name = candidate.replace(".png", "")
            tokens = (cached_tokens or {}).get(candidate)
            if tokens is None:
                tokens = self.tokenize(self.normalize_name(candidate_name))
            score = self.weighted_similarity(target_tokens, tokens)
            if score > best_score + 0.001:
                best_score, best_candidates = score, [candidate]
            elif abs(score - best_score) <= 0.001:
                best_candidates.append(candidate)
            if best_score >= 0.85:
                break
        if not best_candidates or best_score < 0.4:
            return None

        if self.preferred_region:
            for candidate in best_candidates:
                for region in re.findall(r"\(([^)]*?)\)", candidate, re.IGNORECASE):
                    if self.preferred_region in region.upper():
                        return candidate
        return min(best_candidates, key=len)

    def find_best_named_item(self, target: str, items, get_name):
        named = [(item, get_name(item)) for item in items]
        named = [(item, name) for item, name in named if isinstance(name, str) and name.strip()]
        match = self.find_best_match(target, [name for _, name in named])
        if match is None:
            return None
        return next(item for item, name in named if name == match)
