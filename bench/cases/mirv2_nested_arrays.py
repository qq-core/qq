"""Nested fixed storage cases for the strict MIR C11 comparison."""


def nested_arrays():
    yield "nested_copy", """struct Tile: values i16[3], mark int

run(i i8) int:
 tiles Tile[2]=[Tile{values=[3,5,7] mark=9},Tile{values=[11,13,17] mark=19}]
 saved=tiles[i]
 tiles[0]=tiles[i]
 tiles[i].values[1]=79
 tiles[0].mark+=2
 assert(saved.values[1]==13&&tiles[0].values[1]==13)
 (saved.values[2] as int)+tiles[0].mark

main() int: run(1)
""", 38, 2, None, None

    yield "nested_matrix", """run(i uint,j byte) int:
 a int[3][2]=[[3,5,7],[11,13,17]]
 b int[3][2]
 b[0]=a[i]
 b[1][j]+=a[i][j]
 a[i]=[b[0][1],b[1][j],b[0][0]]
 a[i][0]+a[i][1]+a[i][2]+b[0][2]

main() int: run(1,2)
""", 58, 2, None, None

    yield "nested_view", """struct Box: data int[4][2]

read(a const []int,i uint) int: a[i]+(a.len as int)

pick(i uint,j uint) int:
 boxes Box[2]
 boxes[1].data[0]=[3,5,7,11]
 row=boxes[i].data[j][1..4]
 i=0
 j=1
 total int=0
 for v in row[1..]: total+=v
 if i==0: total+=row[0]
 total+read(row,match j { 1 => 1, _ => 2 })

main() int: pick(1,0)
""", 33, 3, None, None

    yield "nested_implicit_view", """read(a const []int,n uint) int: a[n]

run(i uint) int:
 a int[2][2]=[[5,7],[11,13]]
 read(a[i],match i { 1 => 0, _ => 1 })

main() int: run(1)
""", 11, 3, None, None

    yield "nested_literal", """main() int:
 [[3,5],[7,11]][1][1] as int
""", 11, 1, None, None

    indexed = """struct Row: cells int[3], mark int

column(j i8,ok bool) i8!column:
 if !ok: fail column
 j

rhs(n int,ok bool) int!rhs:
 if !ok: fail rhs
 n

visit(i i8,j i8,col_ok,rhs_ok bool) int!column|rhs:
 a Row[2]
 a[1].cells[2]=19
 a[i].cells[column(j,col_ok)?]+=rhs(5,rhs_ok)?
 a[i].mark=rhs(7,rhs_ok)?
 a[i].cells[j]+a[i].mark

main() int!column|rhs: visit(%d,%d,%s,%s)?
"""
    for name, i, j, col_ok, rhs_ok, status, tag, trap in (
        ("resumed", 1, 2, "true", "true", 31, None, None),
        ("outer_bound", -1, -1, "false", "false", 1, None, 5),
        ("inner_error", 1, -1, "false", "false", 1, "column", None),
        ("inner_bound", 1, -1, "true", "false", 1, None, 5),
        ("rhs_error", 1, 2, "true", "false", 1, "rhs", None),
    ):
        yield f"matrix_{name}", indexed % (i, j, col_ok, rhs_ok), status, 4, tag, trap

    set_row = """value(ok bool) int!missing:
 if !ok: fail missing
 23

fill(i i8,ok bool) int!missing:
 a int[3][2]=[[3,5,7],[11,13,17]]
 a[i]=[a[i][2],value(ok)?,a[i][0]]
 a[i][0]+a[i][1]*2+a[i][2]*3

main() int!missing: fill(%d,%s)?
"""
    for name, i, ok, status, tag, trap in (
        ("copy", 1, "true", 96, None, None),
        ("failed", 0, "false", 1, "missing", None),
        ("invalid", 2, "false", 1, None, 5),
    ):
        yield f"row_{name}", set_row % (i, ok), status, 3, tag, trap

    yield "matrix_iteration", """struct Pair: values int[2], keep bool

main() int:
 rows Pair[3]=[Pair{values=[3,5] keep=true},Pair{values=[7,11]},Pair{values=[13,17] keep=true}]
 sum int=0
 for i,row in rows if row.keep:
  copy=row
  copy.values[0]+=1
  for value in copy.values: sum+=value
  if i==0: continue
  break
 assert(rows[0].values[0]==3)
 grid int[2][2]=[[3,5],[7,11]]
 for cells in grid:
  for n in cells: sum+=n
 sum
""", 66, 1, None, None
