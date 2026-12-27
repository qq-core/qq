("(" @open ")" @close)
(["{" ".{"] @open "}" @close)
(["[" "?["] @open "]" @close)
(string "\"" @open "\"" @close)
(character "'" @open "'" @close)

(type_parameters "<" @open ">" @close)
(type_arguments "<" @open ">" @close)
(cast_type_arguments "<" @open ">" @close)
