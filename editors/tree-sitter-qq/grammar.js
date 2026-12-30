// qq uses optional commas in calls, records, arrays and parameter groups.
const list = item => repeat(seq(item, optional(',')))
const separated = (item, sep = ',') => seq(item, repeat(seq(sep, item)))
const body = ($, item, separator = $._sep) => seq(item, repeat(seq(separator, item)), optional(separator))
const blockBody = ($, item, separator = $._sep) =>
  seq(item, repeat(choice(seq(separator, item), $.if_expression)), optional(separator))
// Grouping hides newlines between operators and operands in records and match arms.
// Braced statement bodies still allow a dereference to start a new line.
const parens = ($, item, start = '(') => seq(start, $._enter_group, item, $._end_paren)
const brackets = ($, item, start = '[') => seq(start, $._enter_group, item, $._end_bracket)
const brace = ($, start, content, marker = $._enter_brace) =>
  seq(start, marker, optional($._sep), content, $._end_brace)
const suite = ($, item, empty = false, separator = $._sep, inlineBracedStart = '{', bodyBuilder = body,
  marker = $._enter_brace) => {
  const contents = empty ? optional(bodyBuilder($, item, separator)) : bodyBuilder($, item, separator)
  const braces = start => brace($, start, contents, marker)
  const directBraced = braces('{')
  const inline = choice(
    ...(inlineBracedStart ? [braces(inlineBracedStart)] : []),
    seq($._indent, contents, $._dedent),
  )
  return choice(directBraced, seq(':', choice(
    inline,
    item,
    ...(empty ? [$._newline] : []),
  )))
}
const fieldSuite = $ => choice(
  seq('{', optional($._sep), optional(body($, $.fields)), '}'),
  seq(':', choice(
    seq($._indent, optional(body($, $.fields)), $._dedent),
    $.inline_fields,
    $._newline,
  )),
)
const bracedBody = ($, item, separator = $._sep, start = '{', bodyBuilder = body) =>
  brace($, start, optional(bodyBuilder($, item, separator)))
const named = name => field('name', name)
const tagBinding = $ => optional(seq('as', named($._identifier)))
const typed = type => field('type', type)
const bound = value => field('value', value)
// A range operator still takes precedence over the dot of a suffix.
const rangeToken = mark => alias(token(prec(2, mark)), mark)
const range = () => choice(rangeToken('..'), rangeToken('..='))
const earlyExit = ($, result = $.return_statement) =>
  choice(result, $.fail_statement, $.break_statement, $.continue_statement)
// An omitted comma can separate a name from the next record in an argument list.
const withRecord = ($, value) => choice(value, alias($._spaced_record, $.record))
const returnStatement = ($, value = $._bound_value) => seq(field('keyword', 'return'), optional(value))
const fallback = $ => choice($._expr, alias($._fallback_block, $.block),
  earlyExit($, alias($._fallback_return, $.return_statement)))
const binary = [
  ['||'], ['&&'], ['==', '!=', '<', '>', '<=', '>='], ['??'], ['|'],
  ['^'], ['&'], ['<<', '>>'], ['+', '-'], ['*', '/', '%'],
]

const operators = $ => [$.binary_expression, $.unary_expression, $.in_expression, $.cast_expression]
const closedOperands = $ => [
  $._identifier, $.integer, $.float, $.string, $.raw_string, $.character, $.format_string,
  $.boolean, $.none,
  $.tuple, $.array, $.record, $.variant_expression, $.parenthesized_expression,
  $.try_expression, $.member_expression, $.generic_expression, $.index_expression,
  $.call_expression,
]
const inlineSuites = $ => [
  $.match_expression, $.trust_expression, $.lambda_expression, alias($._keyword_catch, $.catch_expression),
]
const operands = $ => [...closedOperands($), ...inlineSuites($), $.catch_expression]

module.exports = grammar({
  name: 'qq',
  word: $ => $.identifier_word,
  externals: $ => [$._indent, $._dedent, $._newline, $._braced_block_start, $.semicolon_elif,
    $.cast_type_arguments_start, $.generic_type_arguments_start, $._in_separator,
    $._hard_braced_block_start,
    $._match_colon_block_start, $._match_arrow_block_start,
    $._if_braced_block_start, $._catch_head, $._grouped_if_head, $.format_string, $.raw_string,
    $._pkg_field, $._readonly_field, $._next_field, $._next_effect,
    $._enter_group, $._enter_match, $._enter_brace, $._leave],
  extras: $ => [/[ \t\n\r]/, $.comment],
  conflicts: $ => [
    [$.argument, $._catch_tags],
    // A brace can open a record, the next argument or a statement block.
    [$.guard_expression, $._generic_head],
    [$._generic_head, $._in_item],
    [$._operand, $._generic_head, $._catch_tags],
    [$._operand, $._generic_head],
    [$.guard_expression, $._catch_target],
    [$.catch_expression, $._operand],
    [$._in_item, $._catch_target],
    [$._operand, $._catch_target],
    [$.guard_expression, $._operand],
    [$._colon_guard_expression, $._operand],
    [$._operand, $.error_binding],
    [$._member, $.error_binding],
    [$.local_declaration, $._operand, $.error_binding],
    [$.tuple_type, $.pattern],
    [$._member, $.pattern],
    [$.parameter, $.pattern],
    [$._identifier, $.parameter],
    [$._identifier, $._declaration],
    [$._identifier, $.function_type],
    [$._identifier, $.local_declaration],
    [$._identifier, $.use_statement],
    [$._identifier, $.with_statement],
    [$._statement, $.match_arm],
    [$.pattern],
    [$.local_declaration],
    [$._member, $._field],
    [$.variant, $._unit_variant],
    [$._record_fields, $._keyword_catch],
    [$.block, $._record_fields],
    [$._fallback_return],
    [$._record_fields, $._fallback_block],
    [$._statement, $._fallback_block],
    [$._statement, $._bound_value],
    [$._colon_guard_expression, $._expr],
    [$._value, $.guard_expression],
    [$.error_set],
    [$._operand, $._catch_tags],
    [$._operand, $._in_item],
    [$._member, $.named_type],
    [$.unpack, $._operand],
    [$._identifier, $._lambda_head],
    [$.local_declaration, $._operand],
    [$._operand, $.argument],
    [$._member, $.function_declaration],
    [$._member, $._constant],
  ],
  rules: {
    source_file: $ => seq(optional($._sep), optional(body($, $._declaration))),
    _end_brace: $ => seq('}', $._leave),
    _end_paren: $ => seq(')', $._leave),
    _end_bracket: $ => seq(']', $._leave),
    _sep: $ => repeat1(choice(';', $._newline)),
    comment: _ => token(seq('//', /[^\r\n]*/)),
    identifier_word: _ => token(prec(-1, /[A-Za-z_][A-Za-z0-9_]*/)),
    _identifier: $ => choice(alias($.identifier_word, $.identifier), alias('move', $.identifier),
      alias('use', $.identifier), alias('with', $.identifier), alias('let', $.identifier),
      alias('pkg', $.identifier), alias('packed', $.identifier), alias('Fn', $.identifier), alias('OwnedFn', $.identifier)),
    _member: $ => choice($._identifier, alias('type', $.identifier)),
    _declaration: $ => choice($.import_declaration, $.enum_declaration,
      alias($._zero_valid_struct, $.struct_declaration),
      alias($._intrinsic_function, $.function_declaration),
      seq(optional(choice('pub', 'pkg')), choice($.function_declaration, $.struct_declaration, $.constant_declaration)),
      seq(optional('pub'), choice(alias($._constant, $.constant_declaration), $.interface_declaration,
        $.error_declaration, $.global_declaration, $.extern_declaration, $.test_declaration))),
    import_declaration: $ => {
      const path = field('path', choice($.string, $.module_path))
      const items = seq(':', separated($._identifier), optional(','))
      return choice(
        seq('pub', 'import', path, items),
        seq('import', path, optional(choice(seq('.', '*'), items, seq('as', named($._identifier))))),
      )
    },
    module_path: $ => separated($._identifier, '/'),
    test_declaration: $ => seq('test', named(choice($.string, $.raw_string)), $.block),
    // In pkg uint=8 the name is pkg. Visibility on constants requires the const keyword.
    constant_declaration: $ => seq('const', $._constant),
    _constant: $ => seq(named($._identifier), optional($._annotation), '=', bound($._expr)),
    global_declaration: $ => seq('mut', named($._identifier), optional($._annotation), optional(seq('=', bound($._expr)))),
    _annotation: $ => seq(optional(':'), typed($._type)),
    _zero_valid_attr: $ => seq(alias(/@[ \t]*zero_valid/, $.attribute), repeat($._newline)),
    struct_declaration: $ => choice(
      seq(optional('packed'), 'struct', named($._identifier),
        optional($.type_parameters), fieldSuite($)),
      seq('extern', 'struct', named($._identifier))),
    _zero_valid_struct: $ => seq($._zero_valid_attr, optional(choice('pub', 'pkg')),
      optional('packed'), 'struct', named($._identifier), optional($.type_parameters), fieldSuite($)),
    fields: $ => repeat1(seq($._struct_field, optional(choice(',', ';')))),
    inline_fields: $ => prec.right(1, seq($._struct_field,
      repeat(choice(seq(choice(',', ';'), $._struct_field), $._struct_field)), optional(choice(',', ';')))),
    _struct_field: $ => choice($.field_declaration, alias($._modified_field, $.field_declaration)),
    _modified_field: $ => {
      const pkg = alias($._pkg_field, $.field_modifier)
      const readonly = alias($._readonly_field, $.field_modifier)
      return prec.right(seq(choice(seq(pkg, optional(readonly)), readonly), $._field))
    },
    field_declaration: $ => $._field,
    _field: $ => prec.right(seq(named($._identifier), optional(choice($._annotation, $._next_field)))),
    enum_declaration: $ => {
      const open = seq(alias(/@[ \t]*non_exhaustive/, $.attribute), repeat($._newline))
      const zero = $._zero_valid_attr
      const repr = seq(alias(/@[ \t]*repr/, $.attribute), '(', $.enum_representation, ')', repeat($._newline))
      const flags = choice(seq(open, optional(zero)), seq(zero, optional(open)))
      const withRepr = choice(
        seq(repr, optional(flags)),
        seq(open, choice(seq(repr, optional(zero)), seq(zero, repr))),
        seq(zero, choice(seq(repr, optional(open)), seq(open, repr))),
      )
      const head = seq(optional(choice('pub', 'pkg')), 'enum', named($._identifier), optional($.type_parameters))
      // Once a value or a representation is specified, all variants must be units.
      const variants = item => suite($, item, true, $._sep, null)
      const units = variants(alias($._unit_variants, $.variants))
      return choice(
        seq(optional(flags), head, choice(variants($.variants), units)),
        seq(withRepr, head, units),
      )
    },
    enum_representation: _ => /u8|i32|C/,
    variants: $ => repeat1(seq($.variant, optional(','))),
    variant: $ => seq(named($._identifier), optional(seq('(', list(choice($._type, $.field_declaration)), ')'))),
    _unit_variants: $ => repeat1(seq(alias($._unit_variant, $.variant), optional(','))),
    _unit_variant: $ => seq(named($._identifier), optional(seq('(', ')')),
      optional(seq('=', bound(choice($.integer, alias($._negative_integer, $.unary_expression)))))),
    _negative_integer: $ => seq('-', $.integer),
    interface_declaration: $ => seq('iface', named($._identifier), suite($, $.method_signature)),
    method_signature: $ => seq(optional('fn'), named($._member), $._signature),
    error_declaration: $ => seq('type', named($._identifier), '=', $.error_set),
    error_set: $ => seq($._error_member, repeat(choice(seq('|', $._error_member), seq('-', $._error_ref)))),
    _error_member: $ => choice($._error_ref, $.error_payload),
    _error_ref: $ => choice($._identifier, $.qualified_error_alias),
    error_payload: $ => prec(1, seq(named($._identifier), '(', typed($._type), ')')),
    qualified_error_alias: $ => prec(1, seq(field('module', $._identifier), '.', named($._identifier))),
    extern_declaration: $ => seq('extern', optional('fn'), optional($.string), named($._identifier),
      $._signature, repeat($.contract)),
    function_declaration: $ => seq(optional('fn'), optional('!'),
      optional(seq(field('receiver', $._identifier), optional($.type_parameters), '.')),
      named($._member), optional($.type_parameters), $._function_signature, repeat($.contract), $._function_body),
    _intrinsic_function: $ => seq(alias(/@[ \t]*intrinsic/, $.attribute), '(', $._identifier, ')',
      repeat($._newline), optional(choice('pub', 'pkg')), optional('fn'), named($._member),
      $.parameters, optional($._return_type), $._function_body),
    _function_body: $ => field('body', choice($.block, $.match_expression)),
    _signature: $ => seq($._signature_core, optional($.effects)),
    _function_signature: $ => seq($._signature_core, optional(alias($._function_effects, $.effects))),
    _signature_core: $ => seq($.parameters, optional($._return_type), optional(seq('!', optional($.error_set)))),
    parameters: $ => parens($, list($.parameter)),
    parameter: $ => prec.right(seq(optional('use'), named($._identifier), optional($._annotation),
      optional(seq('=', bound($._expr))))),
    effects: $ => seq('uses', repeat1(seq($.effect, optional(',')))),
    _function_effects: $ => seq('uses', repeat1(seq(choice($.effect, $.forwarded_effect), optional(',')))),
    forwarded_effect: $ => seq('..', named($._identifier)),
    effect: _ => choice('alloc', 'io', 'mem', 'net', 'mmio', 'panic', 'trap', 'sync', 'state', 'div'),
    contract: $ => prec.right(0, seq(choice('req', 'ens', 'inv'), $._expr)),

    type_parameters: $ => seq('<', separated($._identifier), optional(','), '>'),
    type_arguments: $ => seq('<', separated($._type), optional(','), '>'),
    _return_type: $ => seq(optional('->'), field('result', $._type)),
    _type: $ => choice($.named_type, $._composite_type),
    _cast_type: $ => choice($.cast_named_type, $._composite_type),
    _composite_type: $ => choice($.pointer_type, $.slice_type, $.array_type, $.optional_type,
      $.tuple_type, $.function_type),
    // An adjacent dot starts a member or qualified type before a record can start.
    _suffix_dot: _ => choice(alias(token.immediate(prec(1, '.')), '.'), '.'),
    cast_named_type: $ => prec.right(1, seq(optional(seq($._identifier, $._suffix_dot)), named($._member),
      optional($.cast_type_arguments))),
    cast_type_arguments: $ => prec.dynamic(2, seq(alias($.cast_type_arguments_start, '<'),
      separated($._type), optional(','), '>')),
    _generic_type_arguments: $ => seq(alias($.generic_type_arguments_start, '<'),
      separated($._type), optional(','), '>'),
    named_type: $ => prec.right(seq(optional(seq($._identifier, $._suffix_dot)), named($._member), optional($.type_arguments))),
    // In *const []T the const qualifies the pointer. Resolve that choice before parsing T.
    _pointer_start: _ => prec.right(choice('*', seq('const', '*'), seq('*', 'const'))),
    pointer_type: $ => seq($._pointer_start, $._type),
    _slice_start: $ => seq(optional('const'), '[', $._enter_group, $._end_bracket),
    slice_type: $ => seq($._slice_start, $._type),
    _array_extent: $ => brackets($, $._expr),
    array_type: $ => prec.right(1, choice(seq($._array_extent, $._type), seq($.named_type, repeat1($._array_extent)))),
    optional_type: $ => seq('?', $._type),
    tuple_type: $ => seq('(', list($._type), ')'),
    // A bang belongs to the outer signature when a function returns a callable.
    // Parentheses around a fallible callback start a separate type.
    function_type: $ => prec.right(choice(seq('fn', $._callable_signature),
      seq(choice('Fn', 'OwnedFn'), $._callable_signature, optional(alias($._callback_effects, $.effects))))),
    _callback_effects: $ => seq('uses', $.effect, repeat(seq($._next_effect, optional(','), $.effect))),
    _callable_signature: $ => prec.left(seq($._callable_result, optional($._callable_errors))),
    _callable_result: $ => prec.right(seq($.tuple_type, optional($._return_type))),
    _callable_errors: $ => prec.right(seq('!', optional(choice($.error_set, seq('{', '}'))))),

    block: $ => prec.dynamic(5, suite($, $._statement, true, $._sep,
      alias($._braced_block_start, '{'), ($, item, sep) => $._statement_block_body)),
    loop_block: $ => prec.dynamic(5, suite($, $._statement, true, $._sep,
      alias($._hard_braced_block_start, '{'), ($, item, sep) => $._statement_block_body)),
    _match_braced_block: $ => choice(
      bracedBody($, $._statement, $._sep,
        alias($._match_colon_block_start, '{'), ($, item, sep) => $._statement_block_body),
      bracedBody($, $._statement, $._sep,
        alias($._match_arrow_block_start, '{'), ($, item, sep) => $._statement_block_body),
    ),
    match_colon_block: $ => prec.left(20, choice(
      $._match_braced_block,
      seq($._indent, $._statement_block_body, $._dedent),
      body($, $._statement, $._sep),
    )),
    match_arrow_block: $ => prec.dynamic(20, $._match_braced_block),
    if_braced_block: $ => prec.dynamic(20, seq(':', bracedBody($, $._statement, $._sep,
      alias($._if_braced_block_start, '{'), ($, item, sep) => $._statement_block_body))),
    _statement: $ => choice(earlyExit($),
      $.defer_statement, $.use_statement, $.with_statement, $.for_statement, $.while_statement,
      $.assignment, $.local_declaration, $.update_statement, withRecord($, $._value)),
    _statement_block_body: $ => blockBody($, $._statement, $._sep),
    return_statement: $ => prec.right(returnStatement($, withRecord($, $._bound_value))),
    fail_statement: $ => prec.right(seq(field('keyword', 'fail'), $._identifier,
      optional(parens($, field('payload', $._expr))))),
    break_statement: _ => seq(field('keyword', 'break')),
    continue_statement: _ => seq(field('keyword', 'continue')),
    defer_statement: $ => seq('defer', choice($.block, $._statement)),
    use_statement: $ => seq('use', named($._identifier), '=', $._assigned),
    with_statement: $ => prec.right(seq('with', $._expr)),
    // Finish the innermost statement before reducing an inline branch to a value.
    assignment: $ => prec(1, seq(field('left', choice($._expr, $.unpack)),
      field('operator', choice('=', ':=', '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^=', '<<=', '>>=', '??=', 'min=', 'max=')),
      $._assigned)),
    unpack: $ => seq($._identifier, repeat1(seq(',', $._identifier))),
    local_declaration: $ => choice(
      seq(named($._identifier), typed($._type), optional(seq('=', $._assigned))),
      prec.dynamic(1, seq(field('keyword', 'let'), named(choice($._identifier, $.unpack)), '=',
        bound($._expr), 'else', field('alternative', $.block))),
    ),
    update_statement: $ => prec(1, seq($._expr, choice('++', '--'))),
    _assigned: $ => {
      const expr = bound(withRecord($, $._bound_value))
      return choice(expr, seq($._indent, expr, $._dedent))
    },
    _value: $ => choice($._expr, $.guard_expression),
    _bound_value: $ => choice($._value, alias($._colon_guard_expression, $.guard_expression)),
    guard_expression: $ => prec.right(seq($._expr, 'else', choice(earlyExit($),
      $._identifier, $.call_expression, bracedBody($, $._statement)))),
    _colon_guard_expression: $ => {
      const fallback = seq('else', alias($._colon_block, $.block))
      // An inline else branch can contain its own fallback.
      return prec.right(choice(
        seq(choice(...operators($), ...operands($)), fallback),
        prec.dynamic(-1, seq($.if_expression, fallback)),
      ))
    },
    _colon_block: $ => seq(':', choice($._statement, seq($._indent, $._statement_block_body, $._dedent))),
    _condition: $ => seq(optional(seq(named($._identifier), choice('=', ':='))), field('condition', $._expr)),
    if_expression: $ => prec.right(seq('if', $._condition,
      choice(alias($.if_braced_block, $.block), $.block),
      repeat($.elif_clause), optional($.else_clause))),
    elif_clause: $ => choice(seq('elif', $._condition, $.block),
      seq($.semicolon_elif, 'elif', $._condition, $.block)),
    else_clause: $ => seq('else', $.block),
    for_statement: $ => seq('for', named($._identifier), $._iteration, optional(seq('if', $._expr)),
      repeat($.contract), $.loop_block),
    // Share the loop header across filters and contracts to keep the parse table small.
    _iteration: $ => choice(seq(range(), $._expr), seq(optional(seq(',', named($._identifier))),
      'in', $._expr, optional(seq(range(), $._expr)))),
    while_statement: $ => seq('while', $._condition, repeat($.contract), $.loop_block),
    trust_expression: $ => seq('trust', optional('arena'), $.block),
    match_expression: $ => seq('match', $._expr, suite($, $.match_arm, true,
      optional(choice(',', $._sep)), '{', body, $._enter_match)),
    match_arm: $ => seq(
      separated($.pattern, choice('|', ',')),
      choice(
        seq('=>', choice($.match_arrow_block, $._statement)),
        seq(':', choice($.match_colon_block, $._value)),
        $.match_arrow_block,
        $._value,
      ),
    ),
    pattern: $ => choice($.string, $.boolean, seq($._endpoint, optional(seq(range(), $._endpoint))),
      seq(optional(seq(optional($._identifier), '.')), $._identifier, optional(seq('(', list($._identifier), ')')))),
    _endpoint: $ => choice($.character, seq(optional('-'), $.integer)),

    // Suffixes bind to an operand. Use parentheses to attach them to the result of an operation.
    _operand: $ => choice($.if_expression, ...operands($)),
    _expr: $ => choice($._operand, ...operators($)),
    parenthesized_expression: $ => parens($, withRecord($, $._delimited_value)),
    _delimited_value: $ => choice($._bound_value, alias($._grouped_if, $.if_expression)),
    _grouped_if: $ => prec.right(seq(alias($._grouped_if_head, 'if'), $._condition,
      alias($._grouped_branch, $.block),
      repeat(alias($._grouped_elif, $.elif_clause)),
      optional(alias($._grouped_else, $.else_clause)))),
    _grouped_branch: $ => prec(1, seq(':', $._statement)),
    _grouped_elif: $ => seq('elif', $._condition, alias($._grouped_branch, $.block)),
    // Bind else to this condition before considering a fallback on the returned value.
    _grouped_else: $ => prec.dynamic(1, seq('else', alias($._grouped_branch, $.block))),
    tuple: $ => parens($, seq(withRecord($, $._delimited_value), ',', list($._delimited_value))),
    array: $ => brackets($, list($._delimited_value)),
    _record_fields: $ => prec(14, seq($._enter_brace,
      repeat(choice($.argument, $.shorthand, ',', ';', $._newline)), $._end_brace)),
    record: $ => prec(14, seq(
      choice(seq(field('constructor', $._operand), token.immediate('{')), '{', '.{'), $._record_fields)),
    _spaced_record: $ => prec(14, seq(
      field('constructor', choice($._generic_head, $.generic_expression)), '{', $._record_fields)),
    shorthand: $ => prec.right(choice(
      seq('=', $._identifier, '=', bound($._delimited_value)),
      seq('=', $._identifier),
    )),
    variant_expression: $ => seq('.', $._identifier),
    _lambda_head: $ => seq(optional('move'), choice('||', seq('|', list($.parameter), '|'))),
    lambda_expression: $ => prec.right(seq($._lambda_head,
      choice(alias($._colon_block, $.block), prec.dynamic(20, bracedBody($, $._statement, $._sep,
        alias($._hard_braced_block_start, '{'), ($, item, sep) => $._statement_block_body)), $._expr))),
    unary_expression: $ => prec(12, seq(choice('-', '*', '&', '~', '!'), $._expr)),
    binary_expression: $ => choice(...binary.map((ops, i) => prec.left(i + 1,
      seq(field('left', $._expr), field('operator', ops.length === 1 ? ops[0] : choice(...ops)),
        field('right', ops[0] === '??' ? fallback($) : $._expr))))),
    // A bare return can end the condition before the opening brace of an if or loop.
    _fallback_return: returnStatement,
    // A top-level exit selects the block. An exit inside a field still belongs to a record.
    _fallback_block: $ => prec.dynamic(2, seq('{', $._enter_brace, optional($._sep),
      repeat(seq($._statement, $._sep)), earlyExit($), optional($._sep), $._end_brace)),
    _in_item: $ => choice($._identifier, $.integer, $.float, $.string, $.raw_string, $.character,
      $.format_string, $.boolean, $.none, $.member_expression, prec.dynamic(1, $.call_expression),
      $.index_expression, $.tuple, $.array, $.parenthesized_expression, $.variant_expression,
      alias($._negative_integer, $.unary_expression)),
    _in_tail_item: $ => prec(14, $._in_item),
    in_expression: $ => prec.left(3, seq($._expr, 'in', $._in_item,
      repeat(seq($._in_separator, $._in_tail_item)))),
    cast_expression: $ => prec.left(11, seq($._expr, 'as', $._cast_type)),
    try_expression: $ => prec(14, seq($._operand, '?')),
    member_expression: $ => prec(14, seq(withRecord($, $._operand), choice($._suffix_dot, '?.'),
      field('member', choice($._member, $.integer)))),
    _generic_head: $ => choice($._identifier, $.member_expression),
    generic_expression: $ => prec(14, prec.dynamic(1,
      seq($._generic_head, alias($._generic_type_arguments, $.type_arguments)))),
    index_expression: $ => {
      const value = choice($._expr, alias($._grouped_if, $.if_expression))
      const slice = seq(optional(value), choice(rangeToken('..'), ':'), optional(value))
      return prec(14, seq($._operand, brackets($, choice(value, slice), choice(token.immediate('['), '?['))))
    },
    call_expression: $ => prec(14, seq(field('function', $._operand), $.arguments)),
    arguments: $ => parens($, list($.argument), token.immediate('(')),
    argument: $ => seq(optional(seq(named($._identifier), choice('=', ':'))), bound($._delimited_value)),
    catch_expression: $ => choice(
      seq($._catch_target, $._catch_head, '!', $.catch_arm),
      prec.dynamic(1, seq($.catch_expression, $._catch_head, '!', $.catch_arm))),
    // An inline suite binds a handler to its last operand.
    _catch_target: $ => choice(...closedOperands($), prec.dynamic(-1, choice($.if_expression, ...inlineSuites($)))),
    _keyword_catch: $ => prec.right(15, seq($._operand, 'catch', choice(
      alias($._keyword_arm, $.catch_arm), $._statement, alias($._indented_catch_arms, $.block),
      bracedBody($, $.catch_arm, optional(choice(',', $._sep)))))),
    _indented_catch_arms: $ => seq(':', $._indent, body($, $.catch_arm, optional(choice(',', $._sep))), $._dedent),
    _catch_tags: $ => separated(choice($._identifier, $.error_binding), '|'),
    // A tag after catch needs a colon. Num {1} is a fallback record.
    _keyword_arm: $ => seq($._catch_tags, tagBinding($), alias($._keyword_block, $.block)),
    _keyword_block: $ => seq(':', choice($._statement, seq($._indent, $._statement_block_body, $._dedent),
      brace($, alias($._hard_braced_block_start, '{'), optional($._statement_block_body)))),
    catch_arm: $ => seq(optional($._catch_tags), tagBinding($), alias($.loop_block, $.block)),
    // The immediate opening token is also used by ordinary calls after catch.
    error_binding: $ => seq(named($._identifier), choice('(', token.immediate('(')),
      field('binding', $._identifier), ')'),

    boolean: _ => choice('true', 'false'),
    none: _ => 'none',
    integer: _ => /0[xX][a-fA-F0-9_]+|0[bB][01_]+|0[oO][0-7_]+|[0-9][0-9_]*/,
    float: _ => /[0-9][0-9_]*(\.[0-9][0-9_]*([eE][+-]?[0-9][0-9_]*)?|[eE][+-]?[0-9][0-9_]*)/,
    escape: _ => token.immediate(/\\(x[0-9a-fA-F]{2}|[nrtvf0"'\\])/),
    character: $ => seq("'", choice($.escape, token.immediate(/[^'\\\n\r]/)), token.immediate("'")),
    string: $ => seq('"', repeat(choice($.escape, token.immediate(prec(1, /[^"\\\n\r]+/)))), token.immediate('"')),
  },
})
