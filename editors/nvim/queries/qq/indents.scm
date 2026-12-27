[
  (block)
  (loop_block)
  (match_expression)
  (match_colon_block)
  (match_arrow_block)
  (struct_declaration)
  (enum_declaration)
  (interface_declaration)
  (parameters)
  (arguments)
  (tuple)
  (array)
  (record)
] @indent @indent.begin

(lambda_expression "{" @start "}" @end) @indent @indent.begin
["}" "]" ")"] @outdent @indent.end @indent.branch
