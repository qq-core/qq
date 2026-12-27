(
  [
    (comment)+ @doc
    (function_declaration body: (block (comment) @doc . (comment)* @doc .))
  ]?
  .
  [
    (function_declaration !receiver name: (identifier) @name) @definition.function
    (function_declaration receiver: (identifier) name: (identifier) @name) @definition.method
    (extern_declaration name: (identifier) @name) @definition.function
    (method_signature name: (identifier) @name) @definition.method
    (struct_declaration name: (identifier) @name) @definition.type
    (enum_declaration name: (identifier) @name) @definition.type
    (error_declaration name: (identifier) @name) @definition.type
    (interface_declaration name: (identifier) @name) @definition.interface
    (constant_declaration name: (identifier) @name) @definition.constant
    (global_declaration name: (identifier) @name) @definition.variable
  ]
  (#strip! @doc "^//([^/].*|//.*)$|^///? ?")
  (#select-adjacent! @doc @name)
)

(import_declaration path: (_) @name) @reference.module
(import_declaration name: (identifier) @name) @definition.module
(named_type (identifier) @name "." name: (identifier)) @reference.module
(cast_named_type (identifier) @name "." name: (identifier)) @reference.module

(type_parameters (identifier) @name) @definition.type
(function_declaration receiver: (identifier) @name) @reference.type
([
  (named_type name: (identifier) @name)
  (cast_named_type name: (identifier) @name)
] @reference.type
  (#not-any-of? @name
    "void" "bool" "byte" "half" "word" "uint" "int" "usize" "isize" "u8" "u16" "u32" "u64" "i8" "i16" "i32"
    "i64" "f32" "f64" "str" "bytes"))

(fields (field_declaration name: (identifier) @name) @definition.field)
(inline_fields (field_declaration name: (identifier) @name) @definition.field)
(variant (field_declaration name: (identifier) @name type: (_)) @definition.field)
(variant name: (identifier) @name) @definition.constant
((variant (field_declaration !type name: (identifier) @name) @reference.type)
  (#match? @name "^_?[A-Z]"))
(variant_expression (identifier) @name) @reference.constant

(call_expression function: [
  (identifier) @name
  (member_expression member: (identifier) @name)
  (generic_expression [
    (identifier) @name
    (member_expression member: (identifier) @name)
  ])
  (parenthesized_expression [
    (identifier) @name
    (member_expression member: (identifier) @name)
  ])
]) @reference.call

(record constructor: [
  (identifier) @name
  (member_expression member: (identifier) @name)
  (generic_expression [
    (identifier) @name
    (member_expression member: (identifier) @name)
  ])
]) @reference.type

(member_expression member: (identifier) @name) @reference.field
(record (argument name: (identifier) @name) @reference.field)
(shorthand (identifier) @name) @reference.field
