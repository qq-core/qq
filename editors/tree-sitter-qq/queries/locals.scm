[
  (function_declaration)
  (test_declaration)
  (lambda_expression)
  (if_expression)
  (for_statement)
  (while_statement)
  (block)
  (loop_block)
  (match_arm)
  (catch_arm)
] @local.scope

([
  (parameter name: (identifier) @local.definition)
  (local_declaration name: [(identifier) @local.definition (unpack (identifier) @local.definition)])
  (use_statement name: (identifier) @local.definition)
  (for_statement name: (identifier) @local.definition)
  (if_expression name: (identifier) @local.definition)
  (elif_clause name: (identifier) @local.definition)
  (while_statement name: (identifier) @local.definition)
  (error_binding binding: (identifier) @local.definition)
  (catch_arm name: (identifier) @local.definition)
  (pattern "(" (identifier) @local.definition ")")
  (assignment left: [(identifier) @local.definition (unpack (identifier) @local.definition)] operator: ["=" ":="])
]
  (#not-eq? @local.definition "_"))

((identifier) @local.reference
  (#not-eq? @local.reference "_"))
