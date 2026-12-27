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
static bool format_string(TSLexer *l) {
    step(l);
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
            if (c == '"') {
                l->result_symbol = FORMAT_STRING;
                return true;
            }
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

#endif
