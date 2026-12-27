/* Both RTree callback generations use the same box and center coordinates. */
#include <sqlite3.h>
#include "geometry.h"

int qq_intersects(sqlite3_rtree_geometry *g, int n, sqlite3_rtree_dbl *box, int *include) {
    double distance;
    int visibility = qq_ball(n, box, g->nParam, g->aParam, &distance);
    if (visibility < 0) return SQLITE_ERROR;
    *include = visibility != NOT_WITHIN;
    return SQLITE_OK;
}

int qq_nearest(sqlite3_rtree_query_info *q) {
    int visibility = qq_ball(q->nCoord, q->aCoord, q->nParam, q->aParam, &q->rScore);
    if (visibility < 0) return SQLITE_ERROR;
    q->eWithin = visibility;
    return SQLITE_OK;
}
