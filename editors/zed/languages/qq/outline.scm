(comment) @annotation

(function_declaration !receiver name: (_) @name (parameters) @context.extra) @item
(function_declaration receiver: (_) @context "." @context name: (_) @name (parameters) @context.extra) @item
(extern_declaration "extern" @context name: (_) @name (parameters) @context.extra) @item
(method_signature name: (_) @name (parameters) @context.extra) @item

(struct_declaration ["packed" "struct"]+ @context name: (_) @name) @item
(enum_declaration "enum" @context name: (_) @name) @item
(variant name: (_) @name) @item
(interface_declaration "iface" @context name: (_) @name) @item
(error_declaration "type" @context name: (_) @name) @item
(constant_declaration name: (_) @name) @item
(global_declaration "mut" @context name: (_) @name) @item
(test_declaration "test" @context name: (_) @name) @item
