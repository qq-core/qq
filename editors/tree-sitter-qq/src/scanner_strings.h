#ifndef TREE_SITTER_QQ_SCANNER_STRINGS_H_
#define TREE_SITTER_QQ_SCANNER_STRINGS_H_

static void skip_quoted(TSLexer *l) {
    int quote = l->lookahead;
    step(l);
    bool escaped = false;
    while (!l->eof(l) && l->lookahead != '\n' && l->lookahead != '\r') {
        int c = l->lookahead;
        step(l);
        if (escaped) escaped = false;
        else if (c == '\\') escaped = true;
        else if (c == quote) return;
    }
}

// Doubled braces escape literal text. In a field they can close a record
// and the field itself. Quotes inside a field shield their own braces.
static bool format_body(TSLexer *l) {
    if (!take(l, '"')) return false;
    unsigned depth = 0;
    int quote = 0;
    while (!l->eof(l)) {
        int c = l->lookahead;
        step(l);
        if (c == '\\' && (quote || !depth)) {
            if (l->eof(l)) return false;
            if (quote == '\\' && l->lookahead == '"') quote = 0;
            step(l);
        } else if (quote) {
            if (c == quote) quote = 0;
        } else if (!depth) {
            if (c == '"') return true;
            if (c == '\n' || c == '\r') return false;
            if (c == '{' && !take(l, '{')) depth++;
            if (c == '}' && !take(l, '}')) return false;
        } else if (c == '\\' && take(l, '"')) {
            quote = '\\';
        } else if (c == '"' || c == '\'') {
            quote = c;
        } else if (c == '{') {
            depth++;
        } else if (c == '}') {
            depth--;
        }
    }
    return false;
}

static bool raw_body(TSLexer *l) {
    unsigned hashes = 0;
    while (take(l, '#')) hashes++;
    if (!take(l, '"')) return false;
    while (!l->eof(l)) {
        if (l->lookahead != '"') {
            step(l);
            continue;
        }
        step(l);
        unsigned seen = 0;
        while (seen < hashes && take(l, '#')) seen++;
        if (seen == hashes) return true;
    }
    return false;
}

// Speculative block scans consume entire words before looking for a prefix.
// Leave result_symbol and the marked end untouched during lookahead.
static bool prefixed_string(TSLexer *l, int prefix) {
    if (prefix == 'f') {
        if (l->lookahead != '"') return true;
        return format_body(l);
    }
    if (prefix == 'r') {
        if (l->lookahead != '"' && l->lookahead != '#') return true;
        return raw_body(l);
    }
    return true;
}

#endif
