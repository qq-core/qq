(comment) @comment
((comment) @comment.documentation (#match? @comment.documentation "^///([^/]|$)"))
(string) @string
(raw_string) @string
(character) @string @character
(escape) @string.escape
(format_string) @string
(integer) @number
(float) @number.float
(boolean) @constant.builtin
(none) @constant.builtin

[
  "import"
  "pub"
  "pkg"
  "fn"
  "struct"
  "packed"
  "enum"
  "iface"
  "type"
  "const"
  "mut"
  "extern"
  "test"
  "uses"
  "req"
  "ens"
  "inv"
  "trust"
  "arena"
  "use"
  "with"
  "defer"
  "move"
] @keyword

(local_declaration keyword: "let" @keyword)

[
  "if"
  "elif"
  "else"
  "for"
  "in"
  "while"
  "match"
  "catch"
] @keyword @keyword.control

(return_statement keyword: "return" @keyword @keyword.control)
(fail_statement keyword: "fail" @keyword @keyword.control)
(break_statement keyword: "break" @keyword @keyword.control)
(continue_statement keyword: "continue" @keyword @keyword.control)

(struct_declaration name: (identifier) @type)
(enum_declaration name: (identifier) @type)
(interface_declaration name: (identifier) @type)
(error_declaration name: (identifier) @type)
(function_declaration receiver: (identifier) @type)
(extern_declaration name: (identifier) @function)
(constant_declaration name: (identifier) @constant)
(function_declaration name: (identifier) @function)
(method_signature name: (identifier) @function @function.method)
(parameter name: (identifier) @variable.parameter)
(field_declaration name: (identifier) @property)
(field_modifier) @keyword
(function_type ["Fn" "OwnedFn"] @type)
(forwarded_effect name: (identifier) @variable.parameter)
(error_payload name: (identifier) @constant)
(named_type name: (identifier) @type)
(cast_named_type name: (identifier) @type)
(type_parameters (identifier) @type.parameter)
(variant name: (identifier) @constant)
(variant "=" @operator)
(attribute) @attribute
(enum_representation) @type.builtin
((variant (field_declaration !type name: (identifier) @type))
  (#match? @type "^_?[A-Z]"))
(variant_expression (identifier) @constant)
(member_expression member: (identifier) @property)
((generic_expression [
  (identifier) @function
  (member_expression member: (identifier) @function)
])
  (#not-match? @function "^_?[A-Z]"))
(record constructor: (generic_expression [
  (identifier) @type
  (member_expression member: (identifier) @type)
]))
(call_expression function: [
  (identifier) @function @function.call
  (member_expression member: (identifier) @function @function.call)
  (generic_expression [
    (identifier) @function.call
    (member_expression member: (identifier) @function.call)
  ])
  (parenthesized_expression [
    (identifier) @function @function.call
    (member_expression member: (identifier) @function @function.call)
  ])
])
((call_expression function: [
  (identifier) @function.builtin
  (generic_expression (identifier) @function.builtin)
  (parenthesized_expression (identifier) @function.builtin)
])
  (#any-of? @function.builtin
    "arg" "alloc" "assert" "alignof" "asm_u32" "align_up" "args_len" "atomic_add" "atomic_cas" "atomic_sub"
    "atomic_load" "atomic_xchg" "atomic_store" "bswap32" "bswap64" "clz" "ctz" "clock_ns" "close_fd" "cond_new"
    "crc32_u8" "cond_free" "cond_wait" "cpu_count" "crc32_u32" "crc32_u64" "chmod_exec" "cond_signal"
    "cond_broadcast" "comptime_error" "cond_wait_timeout" "drop_val" "exit" "eputs" "free" "file_size"
    "file_sync" "file_stat" "file_exists" "fd_set_nonblock" "getenv" "load" "mkdir" "memcpy" "memzero"
    "mutex_new" "mutex_free" "mutex_lock" "mutex_unlock" "open_fd" "puts" "popcnt" "print_u" "print_i" "print_f"
    "poll_fds" "pread_fd" "path_stat" "pwrite_fd" "realloc" "read_fd" "run_proc" "remove_file" "store" "sizeof"
    "seek_fd" "sys_udp" "sleep_ns" "sys_fs_at" "sys_rmdir" "sys_getpid" "sys_random" "sys_rename" "signal_take"
    "sys_reactor" "sys_unix_ms" "sys_clock_ms" "sha256_block" "sys_read_dir" "sys_realpath" "sys_path_kind"
    "sys_hash_seed" "signal_install" "sys_fs_lock_range" "sys_reset_child_signal" "trap" "tcp_accept"
    "tcp_listen" "tcp_connect" "thread_join" "truncate_fd" "thread_spawn" "tcp_local_port" "umulh"
    "volatile_load" "volatile_store" "write_fd"))

([
  (named_type . name: (identifier) @type.builtin)
  (cast_named_type . name: (identifier) @type.builtin)
  (variant (field_declaration !type name: (identifier) @type.builtin))
]
  (#any-of? @type.builtin
    "void" "bool" "byte" "half" "word" "uint" "int" "usize" "isize" "u8" "u16" "u32" "u64" "i8" "i16" "i32"
    "i64" "f32" "f64" "str" "bytes"))

(effect) @attribute
(record (argument name: (identifier) @property))
(shorthand (identifier) @property)
(assignment operator: _ @operator)
(update_statement ["++" "--"] @operator)
["(" ")" "[" "]" "{" "}" ".{" "?["] @punctuation.bracket
["," ":" "." ";"] @punctuation.delimiter

[
  "+"
  "-"
  "*"
  "/"
  "%"
  "=="
  "!="
  "<"
  ">"
  "<="
  ">="
  "&&"
  "||"
  "??"
  "!"
  "~"
  "&"
  "|"
  "^"
  "<<"
  ">>"
  "as"
  "?"
  "?."
  ".."
  "..="
  "=>"
  "->"
] @operator
