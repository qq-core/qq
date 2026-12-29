// A dedent leaves the newline for the enclosing block. Several levels can
// end at the same offset, including the end of an unterminated last line.
#include "tree_sitter/alloc.h"
#include "tree_sitter/parser.h"
#include <string.h>

enum Token { INDENT, DEDENT, NEWLINE, BRACED_BLOCK_START, SEMICOLON_ELIF,
    CAST_TYPE_ARGUMENTS_START, GENERIC_TYPE_ARGUMENTS_START,
    IN_SEPARATOR, HARD_BRACED_BLOCK_START, MATCH_COLON_BLOCK_START,
    MATCH_ARROW_BLOCK_START, IF_BRACED_BLOCK_START, CATCH_HEAD, GROUPED_IF_HEAD, FORMAT_STRING,
    RAW_STRING,
    PKG_FIELD, READONLY_FIELD, NEXT_FIELD, NEXT_EFFECT,
    ENTER_GROUP, ENTER_MATCH, ENTER_BRACE, LEAVE };
enum { MAX_LAYOUT_DEPTH = TREE_SITTER_SERIALIZATION_BUFFER_SIZE / sizeof(uint16_t) };
typedef struct {
    uint16_t col[MAX_LAYOUT_DEPTH];
    uint8_t catch_layout[(MAX_LAYOUT_DEPTH + 7) / 8];
    uint8_t match_arms[(MAX_LAYOUT_DEPTH + 7) / 8];
    unsigned depth, catch_layout_size, grouped_depth;
    bool pending_newline, catch_indent_pending, after_catch_dedent;
} Layout;

void *tree_sitter_qq_external_scanner_create(void) {
    return ts_calloc(1, sizeof(Layout));
}

void tree_sitter_qq_external_scanner_destroy(void *p) {
    ts_free(p);
}

unsigned tree_sitter_qq_external_scanner_serialize(void *p, char *buf) {
    Layout *s = p;
    if (s->depth > MAX_LAYOUT_DEPTH) return 0;
    unsigned size = 0;
    unsigned prev = 0;
    for (unsigned i = 0; i < s->depth; i++) {
        unsigned col = s->col[i];
        if (col <= prev) return 0;
        unsigned delta = col - prev;
        prev = col;
        while (delta >= 0x80) {
            if (size >= TREE_SITTER_SERIALIZATION_BUFFER_SIZE - 1) return 0;
            buf[size++] = (char)((delta & 0x7f) | 0x80);
            delta >>= 7;
        }
        if (size >= TREE_SITTER_SERIALIZATION_BUFFER_SIZE - 1) return 0;
        buf[size++] = (char)delta;
    }
    if (s->grouped_depth) {
        unsigned bytes = (s->grouped_depth + 7) / 8;
        if (bytes > sizeof(s->match_arms) || size + bytes + 2 >= TREE_SITTER_SERIALIZATION_BUFFER_SIZE) return 0;
        memcpy(buf + size, s->match_arms, bytes);
        size += bytes;
        buf[size++] = (char)s->grouped_depth;
        buf[size++] = (char)(s->grouped_depth >> 8);
    }
    unsigned catch_size = s->catch_layout_size;
    if (size + catch_size + (catch_size != 0) >= TREE_SITTER_SERIALIZATION_BUFFER_SIZE) return 0;
    if (catch_size) {
        memcpy(buf + size, s->catch_layout, catch_size);
        size += catch_size;
        buf[size++] = (char)catch_size;
    }
    buf[size++] = s->pending_newline | (s->after_catch_dedent << 1) |
        (s->catch_indent_pending << 2) | ((catch_size != 0) << 3) | ((s->grouped_depth != 0) << 4);
    return size;
}

void tree_sitter_qq_external_scanner_deserialize(void *p, const char *buf, unsigned len) {
    Layout *s = p;
    s->depth = s->grouped_depth = 0;
    s->catch_layout_size = 0;
    s->pending_newline = false;
    s->after_catch_dedent = false;
    s->catch_indent_pending = false;
    if (len == 0 || len > TREE_SITTER_SERIALIZATION_BUFFER_SIZE) return;
    unsigned end = len - 1;
    unsigned flags = (unsigned char)buf[end];
    if (flags > 31) return;
    if ((flags & 8) != 0) {
        if (end == 0) return;
        unsigned catch_size = (unsigned char)buf[--end];
        if (catch_size == 0 || catch_size > sizeof(s->catch_layout) || catch_size > end) return;
        end -= catch_size;
        memcpy(s->catch_layout, buf + end, catch_size);
        s->catch_layout_size = catch_size;
    }
    if ((flags & 16) != 0) {
        if (end < 2) goto invalid;
        unsigned depth = (unsigned char)buf[--end] << 8;
        depth |= (unsigned char)buf[--end];
        unsigned bytes = (depth + 7) / 8;
        if (!depth || bytes > sizeof(s->match_arms) || bytes > end) goto invalid;
        end -= bytes;
        memcpy(s->match_arms, buf + end, bytes);
        s->grouped_depth = depth;
    }
    s->pending_newline = (flags & 1) != 0;
    s->after_catch_dedent = (flags & 2) != 0;
    s->catch_indent_pending = (flags & 4) != 0;
    unsigned pos = 0;
    unsigned prev = 0;
    while (pos < end) {
        unsigned delta = 0;
        unsigned shift = 0;
        unsigned byte;
        do {
            if (pos >= end || shift > 14) goto invalid;
            byte = (unsigned char)buf[pos++];
            delta |= (byte & 0x7f) << shift;
            shift += 7;
        } while ((byte & 0x80) != 0);
        if (delta == 0 || delta > UINT16_MAX - prev ||
            s->depth >= MAX_LAYOUT_DEPTH) goto invalid;
        prev += delta;
        s->col[s->depth++] = (uint16_t)prev;
    }
    if (s->catch_layout_size > (s->depth + 7) / 8) goto invalid;
    return;

invalid:
    s->depth = s->grouped_depth = 0;
    s->catch_layout_size = 0;
    s->pending_newline = false;
    s->after_catch_dedent = false;
    s->catch_indent_pending = false;
}

static void push_col(Layout *s, unsigned col) {
    unsigned index = s->depth / 8;
    unsigned mask = 1u << (s->depth % 8);
    // An inline handler may first indent inside a match or if. Its else
    // branch can reopen the same indentation level after a dedent.
    if (s->catch_indent_pending || s->after_catch_dedent) {
        while (s->catch_layout_size <= index) s->catch_layout[s->catch_layout_size++] = 0;
        s->catch_layout[index] |= mask;
    }
    s->col[s->depth++] = col;
    s->catch_indent_pending = false;
    s->after_catch_dedent = false;
}

static void pop_col(Layout *s) {
    s->depth--;
    unsigned index = s->depth / 8;
    unsigned mask = 1u << (s->depth % 8);
    s->after_catch_dedent = index < s->catch_layout_size && (s->catch_layout[index] & mask) != 0;
    if (!s->after_catch_dedent) return;
    s->catch_layout[index] &= ~mask;
    while (s->catch_layout_size && !s->catch_layout[s->catch_layout_size - 1]) s->catch_layout_size--;
}

static bool catch_head(TSLexer *l);

static void step(TSLexer *l) {
    l->advance(l, false);
}

static unsigned spaces(TSLexer *l) {
    unsigned col = 0;
    while (l->lookahead == ' ' || l->lookahead == '\t') {
        col = l->lookahead == ' ' ? col + 1 : (col + 4) & ~3u;
        step(l);
    }
    return col;
}

static bool newline(TSLexer *l) {
    if (l->lookahead != '\r' && l->lookahead != '\n') return false;
    if (l->lookahead == '\r') step(l);
    if (l->lookahead == '\n') step(l);
    return true;
}

static bool take(TSLexer *l, int c) {
    if (l->lookahead != c) return false;
    step(l);
    return true;
}

static bool skip_line_comment(TSLexer *l) {
    if (!take(l, '/') || !take(l, '/')) return false;
    while (!l->eof(l) && l->lookahead != '\n' && l->lookahead != '\r') step(l);
    return true;
}

// Peek through blank and comment lines, but keep the comment nodes in the tree.
static unsigned next_line(TSLexer *l) {
    do {
        unsigned col = spaces(l);
        if (l->lookahead != '\n' && l->lookahead != '\r' && !skip_line_comment(l)) return col;
    } while (newline(l));
    return 0;
}

static bool branch(TSLexer *l) {
    if (!take(l, 'e') || !take(l, 'l')) return false;
    if (l->lookahead == 's') {
        if (!take(l, 's') || !take(l, 'e')) return false;
    } else if (!take(l, 'i') || !take(l, 'f')) return false;
    int c = l->lookahead;
    return !((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
        (c >= '0' && c <= '9') || c == '_');
}

static bool semicolon_elif(TSLexer *l) {
    spaces(l);
    if (!take(l, ';')) return false;
    l->mark_end(l);
    while (true) {
        spaces(l);
        if (l->lookahead != '/') break;
        step(l);
        if (l->lookahead != '/') return false;
        step(l);
        while (!l->eof(l) && l->lookahead != '\n' && l->lookahead != '\r') step(l);
        if (!newline(l)) return false;
    }
    spaces(l);
    if (!take(l, 'e') || !take(l, 'l') || !take(l, 'i') || !take(l, 'f')) return false;
    int c = l->lookahead;
    if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
        (c >= '0' && c <= '9') || c == '_') return false;
    l->result_symbol = SEMICOLON_ELIF;
    return true;
}

static bool ident_start(int c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '_';
}

static bool ident_continue(int c) {
    return ident_start(c) || (c >= '0' && c <= '9');
}

static bool branch_after_layout(TSLexer *l) {
    do {
        spaces(l);
        if (l->lookahead == '/' && !skip_line_comment(l)) return false;
    } while (newline(l));
    return branch(l);
}

#include "scanner_strings.h"
#include "scanner_blocks.h"
#include "scanner_types.h"

// Track delimiters from the first parenthesis or bracket. A nested
// statement block suspends the outer match arm until its closing brace.
static bool delimiter(Layout *s, TSLexer *l, const bool *valid) {
    if (valid[LEAVE]) {
        if (s->grouped_depth) {
            unsigned i = --s->grouped_depth;
            s->match_arms[i / 8] &= ~(1u << (i % 8));
        }
        l->result_symbol = LEAVE;
        return true;
    }
    if (s->grouped_depth || valid[ENTER_GROUP]) {
        unsigned i = s->grouped_depth;
        if (i == MAX_LAYOUT_DEPTH) return false;
        if (i % 8 == 0) s->match_arms[i / 8] = 0;
        if (valid[ENTER_MATCH]) s->match_arms[i / 8] |= 1u << (i % 8);
        s->grouped_depth++;
    }
    l->result_symbol = valid[ENTER_GROUP] ? ENTER_GROUP : valid[ENTER_MATCH] ? ENTER_MATCH : ENTER_BRACE;
    return true;
}

bool tree_sitter_qq_external_scanner_scan(void *p, TSLexer *l, const bool *valid) {
    Layout *s = p;
    // During error recovery all tokens are valid. Skip zero-width markers then.
    bool enter = valid[ENTER_GROUP] || valid[ENTER_MATCH] || valid[ENTER_BRACE];
    if (enter != valid[LEAVE])
        return delimiter(s, l, valid);
    if ((valid[FORMAT_STRING] || valid[RAW_STRING]) && !s->pending_newline) {
        // Inside parentheses and brackets the next line can start a value.
        // The internal lexer would split a prefixed string at its prefix.
        bool layout = valid[DEDENT] || (!s->grouped_depth && (valid[INDENT] || valid[NEWLINE]));
        while (l->lookahead == ' ' || l->lookahead == '\t' ||
               (!layout && (l->lookahead == '\n' || l->lookahead == '\r')))
            l->advance(l, true);
        if (valid[FORMAT_STRING] && take(l, 'f')) {
            if (!format_body(l)) return false;
            l->result_symbol = FORMAT_STRING;
            return true;
        }
        if (valid[RAW_STRING] && take(l, 'r')) {
            if (!raw_body(l)) return false;
            l->result_symbol = RAW_STRING;
            return true;
        }
    }
    bool spaced = false;
    if (valid[HARD_BRACED_BLOCK_START] || valid[MATCH_ARROW_BLOCK_START] ||
        valid[MATCH_COLON_BLOCK_START] || valid[IF_BRACED_BLOCK_START] ||
        valid[BRACED_BLOCK_START]) {
        l->mark_end(l);
        spaces(l);
        spaced = true;
        if (l->lookahead == '{') {
            if (valid[IF_BRACED_BLOCK_START])
                return if_braced_block_start(l, IF_BRACED_BLOCK_START);
            if (valid[MATCH_ARROW_BLOCK_START])
                return hard_braced_block_start(l, MATCH_ARROW_BLOCK_START);
            if (valid[MATCH_COLON_BLOCK_START])
                return braced_block_start(l, MATCH_COLON_BLOCK_START, true);
            if (valid[HARD_BRACED_BLOCK_START])
                return hard_braced_block_start(l, HARD_BRACED_BLOCK_START);
            return braced_block_start(l, BRACED_BLOCK_START, false);
        }
    }
    bool type_args = valid[CAST_TYPE_ARGUMENTS_START] || valid[GENERIC_TYPE_ARGUMENTS_START];
    if (valid[SEMICOLON_ELIF] && (l->lookahead == ' ' || l->lookahead == '\t')) {
        l->mark_end(l);
        spaces(l);
        if (l->lookahead == ';') return semicolon_elif(l);
    }
    if (valid[SEMICOLON_ELIF] && l->lookahead == ';')
        return semicolon_elif(l);
    if (type_args && (l->lookahead == ' ' || l->lookahead == '\t')) {
        l->mark_end(l);
        spaces(l);
        if (type_args && l->lookahead == '<') return type_arguments_start(l, valid);
        spaced = true;
    }
    if (type_args && l->lookahead == '<') return type_arguments_start(l, valid);
    if (valid[IN_SEPARATOR] && l->lookahead == ',') return in_separator(l);
    if (s->pending_newline) {
        s->pending_newline = false;
        if (valid[NEWLINE]) {
            s->after_catch_dedent = false;
            s->catch_indent_pending = false;
            l->result_symbol = NEWLINE;
            return true;
        }
    }
    if (valid[INDENT] && valid[DEDENT] && valid[NEWLINE]) return false;
    if (valid[NEXT_FIELD] || valid[NEXT_EFFECT] || valid[PKG_FIELD] || valid[READONLY_FIELD]) {
        // After the opening indent or separator, a comment can leave a
        // newline before the first field. Keep separators between fields.
        bool first_field = valid[PKG_FIELD] && !valid[NEWLINE];
        while (l->lookahead == ' ' || l->lookahead == '\t' ||
               (first_field && (l->lookahead == '\n' || l->lookahead == '\r')))
            l->advance(l, true);
        if (valid[NEXT_FIELD] && ident_start(l->lookahead)) {
            l->mark_end(l);
            l->result_symbol = NEXT_FIELD;
            return !type_word(l, true, false);
        }
        if (valid[NEXT_EFFECT] && (l->lookahead == ',' || ident_start(l->lookahead))) return next_effect(l, valid);
        if (l->lookahead == 'p' || l->lookahead == 'r') return field_modifier(l, valid);
    }
    if (!spaced) {
        l->mark_end(l);
        spaces(l);
    }
    if (valid[CATCH_HEAD] && l->lookahead == '!') {
        l->mark_end(l);
        if (!catch_head(l)) return false;
        s->catch_indent_pending = true;
        s->after_catch_dedent = false;
        l->result_symbol = CATCH_HEAD;
        return true;
    }
    if (valid[GROUPED_IF_HEAD] && !valid[NEWLINE]) return grouped_if_head(l);
    // Match patterns can follow a colon across a grouped newline too.
    if (s->grouped_depth && valid[INDENT]) return false;
    bool line = newline(l);
    if (!line && !l->eof(l)) return false;
    unsigned top = s->depth ? s->col[s->depth - 1] : 0;
    if (valid[INDENT] && line) {
        l->mark_end(l);
        unsigned col = next_line(l);
        if (col > top && col <= UINT16_MAX && s->depth < MAX_LAYOUT_DEPTH && !l->eof(l)) {
            push_col(s, col);
            l->result_symbol = INDENT;
            return true;
        }
        if (valid[NEWLINE]) {
            s->pending_newline = true;
            s->after_catch_dedent = false;
            s->catch_indent_pending = false;
            l->result_symbol = NEWLINE;
            return true;
        }
        return false;
    }

    unsigned col = spaces(l);
    while (newline(l)) col = spaces(l);
    if (valid[DEDENT] && s->depth && (l->eof(l) || (col < top && l->lookahead != '/'))) {
        pop_col(s);
        l->result_symbol = DEDENT;
        return true;
    }
    if (!line || (!valid[NEWLINE] && !valid[CATCH_HEAD])) return false;
    l->mark_end(l);
    int head = l->lookahead;
    unsigned next_col = next_line(l);
    if (head != '/') next_col = col;
    bool candidate = s->after_catch_dedent && valid[CATCH_HEAD] && next_col == top && l->lookahead == '!';
    if (candidate && catch_head(l)) {
        s->catch_indent_pending = true;
        s->after_catch_dedent = false;
        l->result_symbol = CATCH_HEAD;
        return true;
    }
    // After a value, a format string can start the next field in a record
    // with optional commas. Match arms accept patterns instead. Grouping
    // hides the newline in both lists, even before a leading operator.
    if (s->grouped_depth) {
        unsigned i = s->grouped_depth - 1;
        if (valid[FORMAT_STRING] || valid[RAW_STRING] || (s->match_arms[i / 8] & (1u << (i % 8)))) return false;
    }
    if (!valid[NEWLINE] || (!candidate && branch_after_layout(l))) return false;
    s->after_catch_dedent = false;
    s->catch_indent_pending = false;
    l->result_symbol = NEWLINE;
    return true;
}

static bool catch_tag(TSLexer *l) {
    spaces(l);
    if (!ident_start(l->lookahead)) return false;
    do step(l); while (ident_continue(l->lookahead));
    return true;
}

// Distinguish a continued arm from a new unary expression.
static bool catch_head(TSLexer *l) {
    if (!take(l, '!')) return false;
    bool payload = false;
    for (;;) {
        if (!catch_tag(l)) return false;
        unsigned gap = spaces(l);
        if (take(l, '(')) {
            if (!catch_tag(l)) return false;
            spaces(l);
            if (!take(l, ')')) return false;
            payload = true;
            gap = spaces(l);
        }
        if (take(l, '|')) continue;
        if (take(l, 'a')) {
            if (!take(l, 's') || ident_continue(l->lookahead) || !catch_tag(l)) return false;
            gap = spaces(l);
        }
        if (l->lookahead == ':') return true;
        return l->lookahead == '{' && !payload && gap > 0;
    }
}
