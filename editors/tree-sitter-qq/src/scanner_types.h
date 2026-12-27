#ifndef TREE_SITTER_QQ_SCANNER_TYPES_H_
#define TREE_SITTER_QQ_SCANNER_TYPES_H_

static bool cast_followed_by_operand(TSLexer *l) {
    int c = l->lookahead;
    if (ident_start(c) || (c >= '0' && c <= '9') || c == '"' || c == '\'' ||
        c == '(' || c == '[' || c == '+' || c == '-' || c == '~' || c == '*') return true;
    if (c == '!') {
        step(l);
        return l->lookahead != '=';
    }
    if (c == '&') {
        step(l);
        return l->lookahead != '&';
    }
    return false;
}

static void read_word(TSLexer *l, char *word, unsigned size) {
    unsigned i = 0;
    while (ident_continue(l->lookahead)) {
        if (i + 1 < size) word[i++] = (char)l->lookahead;
        step(l);
    }
    word[i] = 0;
}

// A specialization can be passed or returned without a call. An operand
// after the closing angle instead makes this two comparisons, as in f(a<b,c > d).
static bool generic_suffix(TSLexer *l, bool gap) {
    int c = l->lookahead;
    if (l->eof(l) || c == '\n' || c == '\r' || c == ',' || c == ';' || c == ')' || c == ']' ||
        c == '}' || c == '(' || c == '.' || c == '[' || c == '{' || c == '?') return true;
    if (c == '/') return skip_line_comment(l);
    if (take(l, '!')) return l->lookahead == '=';
    if (take(l, '=')) {
        if (l->lookahead == '=') return true;
        spaces(l);
        return gap && ident_start(l->lookahead);
    }
    if (!ident_start(c)) return false;
    char word[8];
    read_word(l, word, sizeof(word));
    if (word_is(word, "else") || word_is(word, "elif") || word_is(word, "as")) return true;
    spaces(l);
    return l->lookahead == ':' || (take(l, '=') && l->lookahead != '=');
}

static bool type_arguments_end(TSLexer *l, const bool *valid) {
    unsigned gap = spaces(l);
    if (valid[GENERIC_TYPE_ARGUMENTS_START]) {
        l->result_symbol = GENERIC_TYPE_ARGUMENTS_START;
        return generic_suffix(l, gap != 0);
    }
    l->result_symbol = CAST_TYPE_ARGUMENTS_START;
    if (l->lookahead == 'e') return branch(l);
    return l->lookahead == '/' || !cast_followed_by_operand(l);
}

static bool type_argument_start(TSLexer *l) {
    while (true) {
        while (l->lookahead == ' ' || l->lookahead == '\t' ||
               l->lookahead == '\n' || l->lookahead == '\r') step(l);
        if (l->lookahead != '/') break;
        step(l);
        if (l->lookahead != '/') return false;
        while (!l->eof(l) && l->lookahead != '\n' && l->lookahead != '\r') step(l);
    }
    int c = l->lookahead;
    return ident_start(c) || c == '*' || c == '[' || c == '?' || c == '(';
}

static bool type_arguments_start(TSLexer *l, const bool *valid) {
    if (!take(l, '<')) return false;
    l->mark_end(l);
    if (!type_argument_start(l)) return false;
    unsigned angles = 1;
    unsigned parens = 0;
    unsigned brackets = 0;
    bool closed_nested_type = false;
    bool error_set = false;
    int quote = 0;
    bool escaped = false;
    while (!l->eof(l)) {
        int c = l->lookahead;
        if (quote) {
            step(l);
            if (escaped) escaped = false;
            else if (c == '\\') escaped = true;
            else if (c == quote) quote = 0;
            continue;
        }
        if (c == '"' || c == '\'') {
            quote = c;
            step(l);
            continue;
        }
        // A comparison must not consume a later branch, statement or call.
        if (parens == 0 && brackets == 0) {
            if (c == ':' || c == ';' || c == '{' || c == '}' || c == ']' || c == ')' ||
                c == '=' || c == '&' || (c == '|' && !error_set)) return false;
            // The vertical bar can separate errors in a callback type.
            if (c == '!') error_set = true;
            if (c == ',' || c == '<' || c == '>') error_set = false;
            if (c == '-') {
                step(l);
                take(l, '>');
                continue;
            }
        }
        if (c == '/') {
            step(l);
            if (l->lookahead == '/') {
                while (!l->eof(l) && l->lookahead != '\n' && l->lookahead != '\r') step(l);
            }
            continue;
        }
        if (c == '(') parens++;
        else if (c == ')' && parens) parens--;
        else if (c == '[') brackets++;
        else if (c == ']' && brackets) brackets--;
        else if (parens == 0 && brackets == 0 && c == '<') angles++;
        else if (parens == 0 && brackets == 0 && c == '>') {
            if (angles == 1) {
                step(l);
                if (l->lookahead == '=' || (l->lookahead == '>' && !closed_nested_type)) return false;
                return type_arguments_end(l, valid);
            }
            angles--;
            closed_nested_type = true;
        }
        step(l);
    }
    return false;
}

static bool starts_upper(const char *word) {
    char c = word[word[0] == '_'];
    return c >= 'A' && c <= 'Z';
}

static bool one_of(const char *word, const char *const *words) {
    for (; *words; words++) {
        if (word_is(word, *words)) return true;
    }
    return false;
}

// After a bare name, a type ends the group. In "readonly Leaf [2]uint"
// the gap before [ makes Leaf the field name. In "readonly Leaf[2]" it is the type.
static bool type_word(TSLexer *l, bool in_group, bool after_modifier) {
    char word[8];
    read_word(l, word, sizeof(word));
    unsigned gap = spaces(l);
    // The lexer reserves these two words even before a spaced array prefix.
    if (word_is(word, "fn") || word_is(word, "const")) return true;
    if (after_modifier && l->lookahead == ':') return false;
    if (take(l, '[')) {
        spaces(l);
        return !in_group || (!gap && l->lookahead != ']');
    }
    if (starts_upper(word)) return true;
    if (take(l, '.')) {
        spaces(l);
        read_word(l, word, sizeof(word));
        return starts_upper(word) || word_is(word, "type");
    }
    static const char *const types[] = {
        "void", "bool", "byte", "half", "word", "uint", "int", "usize", "isize",
        "u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "f32", "f64", "str", "bytes", NULL,
    };
    return one_of(word, types);
}

static bool field_modifier(TSLexer *l, const bool *valid) {
    bool pkg = l->lookahead == 'p';
    TSSymbol symbol = pkg ? PKG_FIELD : READONLY_FIELD;
    if (!valid[symbol]) return false;
    for (const char *s = pkg ? "pkg" : "readonly"; *s; s++) {
        if (!take(l, *s)) return false;
    }
    l->mark_end(l);
    l->result_symbol = symbol;
    return spaces(l) && ident_start(l->lookahead) && !type_word(l, true, true);
}

// Keep the comma with the parameter list when an effect name has a type
// or its own default. A default of none belongs to the optional callback.
static bool next_effect(TSLexer *l, const bool *valid) {
    static const char *const effects[] = {
        "alloc", "io", "mem", "net", "mmio", "panic", "trap", "sync", "state", "div", NULL,
    };
    l->mark_end(l);
    l->result_symbol = NEXT_EFFECT;
    if (take(l, ',')) spaces(l);
    if (!ident_start(l->lookahead)) return false;
    char word[8];
    read_word(l, word, sizeof(word));
    if (!one_of(word, effects)) return false;
    spaces(l);
    if (take(l, '=')) {
        spaces(l);
        while (take(l, '(')) spaces(l);
        read_word(l, word, sizeof(word));
        return word_is(word, "none");
    }
    if (l->lookahead == ':') return valid[NEWLINE] && !valid[PKG_FIELD];
    if (ident_start(l->lookahead)) return !type_word(l, false, false);
    return l->lookahead != '[' && l->lookahead != '*' && l->lookahead != '?' && l->lookahead != '(';
}

#endif
