/* decompress.c
   Copyright (C) 2023 Daniela Petruzalek

   This program is free software: you can redistribute it and/or modify
   it under the terms of the GNU Affero General Public License as published
   by the Free Software Foundation, either version 3 of the License, or
   (at your option) any later version.

   This program is distributed in the hope that it will be useful,
   but WITHOUT ANY WARRANTY; without even the implied warranty of
   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
   GNU Affero General Public License for more details.

   You should have received a copy of the GNU Affero General Public License
   along with this program.  If not, see <http://www.gnu.org/licenses/>.
*/

/*
    Author Notes
    ============

    This program decompresses .dbc files to .dbf. This code is based on the work
    of Mark Adler <madler@alumni.caltech.edu> (zlib/blast) and Pablo Fonseca
    (https://github.com/eaglebh/blast-dbf).
*/

#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <stdio.h>
#include <stdlib.h>
#include <errno.h>
#include <string.h>
#include <stdint.h>

#include "blast.h"

#define CHUNK 4096
#define DBASE3_MAX_OUTPUT_BYTES (2ULL * 1024ULL * 1024ULL * 1024ULL) /* 2 GiB dBase III ceiling */
#define MAX_EXPANSION_RATIO 100ULL
#define DBF_MIN_HEADER_SIZE 32U
#define DBF_HEADER_SLACK_BYTES 4096ULL

struct in_state {
    FILE          *input;
    unsigned char  hold[CHUNK];
};

struct out_state {
    FILE     *output;
    uint64_t  written;
    uint64_t  max_bytes;
    int       unlimited;
    int       limit_exceeded;
};

static PyObject *decompress(PyObject *self, PyObject *args, PyObject *kwds);
static PyObject *read_dbc(PyObject *self, PyObject *args, PyObject *kwds);

static PyObject *DatasusError;

static PyMethodDef DatasusMethods[] = {
    {"decompress",  (PyCFunction)(void(*)(void))decompress, METH_VARARGS | METH_KEYWORDS, "Decompress a DATASUS *.dbc file into a *.dbf"},
    {"read_dbc",  (PyCFunction)(void(*)(void))read_dbc, METH_VARARGS | METH_KEYWORDS, "Reads a DATASUS *.dbc file to memory"},
    {NULL, NULL, 0, NULL}        /* Sentinel */
};

static struct PyModuleDef datasusmodule = {
    PyModuleDef_HEAD_INIT,
    "datasus",   // name of module
    "tools for handling datasus (*.dbc) files", // module documentation, may be NULL
    -1,          // size of per-interpreter state of the module,
                 // or -1 if the module keeps state in global variables.
    DatasusMethods,
    NULL,
    NULL,
    NULL,
    NULL
};


PyMODINIT_FUNC
PyInit_datasus(void)
{
    PyObject *m;

    m = PyModule_Create(&datasusmodule);
    if (m == NULL)
        return NULL;

    DatasusError = PyErr_NewException("datasus.error", NULL, NULL);
    if (DatasusError == NULL || PyModule_AddObjectRef(m, "error", DatasusError) < 0) {
        Py_CLEAR(DatasusError);
        Py_DECREF(m);
        return NULL;
    }

    if (PyModule_Add(m, "DEFAULT_MAX_OUTPUT_BYTES",
                     PyLong_FromUnsignedLongLong(DBASE3_MAX_OUTPUT_BYTES)) < 0 ||
        PyModule_Add(m, "MAX_EXPANSION_RATIO",
                     PyLong_FromUnsignedLongLong(MAX_EXPANSION_RATIO)) < 0) {
        Py_CLEAR(DatasusError);
        Py_DECREF(m);
        return NULL;
    }

    return m;
}

/* Reentrant input file helper function (per-call buffer in struct in_state) */
static unsigned inf(void *how, unsigned char **buf) {
    struct in_state *st = (struct in_state *)how;

    *buf = st->hold;
    return (unsigned)fread(st->hold, 1, CHUNK, st->input);
}

/* Parse optional max_output_bytes: None = format-grounded guard, >0 = explicit cap, 0 = unlimited */
static int parse_max_output_bytes(PyObject *obj, int *has_explicit_cap, int *unlimited, uint64_t *explicit_cap) {
    *has_explicit_cap = 0;
    *unlimited = 0;
    *explicit_cap = 0;

    if (obj == NULL || obj == Py_None) {
        return 0;
    }
    if (!PyLong_Check(obj) || PyBool_Check(obj)) {
        PyErr_SetString(PyExc_TypeError, "max_output_bytes must be a non-negative integer or None");
        return -1;
    }

    uint64_t val = 0;
    if (PyLong_AsUInt64(obj, &val) < 0) {
        if (PyErr_ExceptionMatches(PyExc_OverflowError)) {
            PyErr_SetString(PyExc_ValueError, "max_output_bytes must be between 0 and UINT64_MAX");
        }
        return -1;
    }

    *has_explicit_cap = 1;
    if (val == 0) {
        *unlimited = 1;
    } else {
        *explicit_cap = val;
    }
    return 0;
}

/* Output file helper function with format-grounded / configurable CWE-409 cap */
static int outf(void *how, unsigned char *buf, unsigned len) {
    struct out_state *st = (struct out_state *)how;

    if (!st->unlimited) {
        if ((uint64_t)len > st->max_bytes || st->written > st->max_bytes - (uint64_t)len) {
            st->limit_exceeded = 1;
            return 1;
        }
    }
    if (fwrite(buf, 1, len, st->output) != len) {
        return 1;
    }
    st->written += (uint64_t)len;
    return 0;
}

static int _decompress(FILE* input, FILE* output, int has_explicit_cap, int unlimited, uint64_t explicit_cap) {
    unsigned char    rawHeader[2] = {0, 0};
    uint16_t         headerSize = 0;
    unsigned char   *buf = NULL;
    int              ret = -1;
    uint64_t         input_size = 0;
    uint64_t         effective_max = 0;
    const char      *limit_reason = "decompressed output exceeds maximum allowed size";
    struct in_state  in_st;
    struct out_state out_st;

    /* Determine compressed input file size for expansion-ratio guard */
    if( fseek(input, 0, SEEK_END) != 0 ) {
        PyErr_SetFromErrno(DatasusError);
        goto _decompress_clean;
    }
    long end_pos = ftell(input);
    if( end_pos < 0 ) {
        PyErr_SetFromErrno(DatasusError);
        goto _decompress_clean;
    }
    input_size = (uint64_t)end_pos;

    /* Process file header - skip 8 bytes */
    if( fseek(input, 8, SEEK_SET) != 0 ) {
        PyErr_SetFromErrno(DatasusError);
        goto _decompress_clean;
    }

    /* Reads two bytes from the header = header size */
    if( fread(rawHeader, 1, 2, input) != 2 ) {
        if( ferror(input) ) {
            PyErr_SetFromErrno(DatasusError);
        } else {
            PyErr_SetString(DatasusError, "truncated dbc file: unable to read header size");
        }
        goto _decompress_clean;
    }

    /* Platform independent code (header size is stored in little endian format) */
    headerSize = (uint16_t)rawHeader[0] | ((uint16_t)rawHeader[1] << 8);
    if( headerSize == 0 ) {
        PyErr_SetString(DatasusError, "invalid dbc file: header size is 0");
        goto _decompress_clean;
    }
    if( headerSize < DBF_MIN_HEADER_SIZE ) {
        PyErr_SetString(DatasusError, "invalid dbc file: header size smaller than 32-byte DBF header");
        goto _decompress_clean;
    }
    
    /* Reset file pointer */
    if( fseek(input, 0, SEEK_SET) != 0 ) {
        PyErr_SetFromErrno(DatasusError);
        goto _decompress_clean;
    }

    buf = (unsigned char*) malloc(headerSize);
    if( buf == NULL ) {
        PyErr_SetString(DatasusError, "not enough memory");
        goto _decompress_clean;
    }

    if( fread(buf, 1, headerSize, input) != headerSize ) {
        if( ferror(input) ) {
            PyErr_SetFromErrno(DatasusError);
        } else {
            PyErr_SetString(DatasusError, "truncated dbc file: header shorter than declared size");
        }
        goto _decompress_clean;
    }

    /* Compute output bound before writing any bytes */
    if( !unlimited ) {
        if( has_explicit_cap ) {
            effective_max = explicit_cap;
            limit_reason = "decompressed output exceeds max_output_bytes limit";
        } else {
            /* 1) 2 GiB dBase III ceiling */
            effective_max = DBASE3_MAX_OUTPUT_BYTES;
            limit_reason = "decompressed output exceeds 2 GiB dBase III ceiling";

            /* 2) DBF header self-consistency bound: header + num_records * record_len + slack */
            uint32_t num_records = (uint32_t)buf[4]
                                 | ((uint32_t)buf[5] << 8)
                                 | ((uint32_t)buf[6] << 16)
                                 | ((uint32_t)buf[7] << 24);
            uint16_t record_len = (uint16_t)buf[10]
                                | ((uint16_t)buf[11] << 8);
            uint64_t data_bytes = (uint64_t)num_records * (uint64_t)record_len;
            uint64_t dbf_bound = (uint64_t)headerSize + data_bytes + DBF_HEADER_SLACK_BYTES;
            if( dbf_bound < effective_max ) {
                effective_max = dbf_bound;
                limit_reason = "decompressed output exceeds DBF header declared size";
            }

            /* 3) 100x expansion-ratio guard against compressed input file size */
            uint64_t ratio_bound = (input_size > UINT64_MAX / MAX_EXPANSION_RATIO)
                                 ? UINT64_MAX
                                 : (input_size * MAX_EXPANSION_RATIO);
            if( ratio_bound < effective_max ) {
                effective_max = ratio_bound;
                limit_reason = "decompressed output exceeds 100x expansion ratio limit";
            }
        }

        if( (uint64_t)headerSize > effective_max ) {
            PyErr_SetString(DatasusError, limit_reason);
            goto _decompress_clean;
        }
    }

    if( fwrite(buf, 1, headerSize, output) != headerSize ) {
        if( ferror(output) ) {
            PyErr_SetFromErrno(DatasusError);
        } else {
            PyErr_SetString(DatasusError, "short write while writing dbf header");
        }
        goto _decompress_clean;
    }

    /* Jump to the data (Skip CRC32) */
    if( fseek(input, (long)headerSize + 4L, SEEK_SET) != 0 ) {
        PyErr_SetFromErrno(DatasusError);
        goto _decompress_clean;
    }

    /* decompress */
    in_st.input = input;
    out_st.output = output;
    out_st.written = (uint64_t)headerSize;
    out_st.max_bytes = effective_max;
    out_st.unlimited = unlimited;
    out_st.limit_exceeded = 0;

    unsigned leftover_in_buf = 0;
    ret = blast(inf, &in_st, outf, &out_st, &leftover_in_buf);
    if( out_st.limit_exceeded ) {
        PyErr_SetString(DatasusError, limit_reason);
        ret = -1;
        goto _decompress_clean;
    }
    if(ret != 0) {
        PyErr_SetString(DatasusError, "error decompressing file: make sure file is downloaded in binary mode and try again");
        goto _decompress_clean;
    }

    /* see if there are any leftover bytes (either buffered or unread in FILE*) */
    if (leftover_in_buf > 0 || fgetc(input) != EOF) {
        PyErr_SetString(DatasusError, "there are leftover bytes after decompression: check file integrity");
        ret = -1;
        goto _decompress_clean;
    }
    if (ferror(input)) {
        PyErr_SetFromErrno(DatasusError);
        ret = -1;
        goto _decompress_clean;
    }

_decompress_clean:
    if(buf) free(buf);
    return ret;
}


/*
    decompress:
    This function decompresses a given .dbc input file into the corresponding .dbf.

    Please provide fully qualified names, including file extension.
 */
static PyObject *
decompress(PyObject *self, PyObject *args, PyObject *kwds) {
    static char *kwlist[] = {"input_file", "output_file", "max_output_bytes", NULL};
    FILE       *input = 0, *output = 0;
    const char *input_file;
    const char *output_file;
    PyObject   *max_bytes_obj = NULL;
    int         has_explicit_cap = 0;
    int         unlimited = 0;
    uint64_t    explicit_cap = 0;
    int         result = -1;

    if (!PyArg_ParseTupleAndKeywords(args, kwds, "ss|O", kwlist, &input_file, &output_file, &max_bytes_obj))
        return NULL;

    if (parse_max_output_bytes(max_bytes_obj, &has_explicit_cap, &unlimited, &explicit_cap) < 0)
        return NULL;

    input = fopen(input_file, "rb");
    if(input == NULL) {
        PyErr_SetFromErrnoWithFilename(DatasusError, input_file);
        goto clean;
    }

    output = fopen(output_file, "wb");
    if(output == NULL) {
        PyErr_SetFromErrnoWithFilename(DatasusError, output_file);
        goto clean;
    }

    result = _decompress(input, output, has_explicit_cap, unlimited, explicit_cap);

clean:
    if(input) fclose(input);
    if(output) fclose(output);

    if (PyErr_Occurred())
        return NULL;

    return Py_BuildValue("i", result);
}


static void cleanup_temp_preserving_error(int fd, PyObject *filename) {
    if (fd < 0 && filename == NULL) {
        return;
    }
    PyObject *exc = PyErr_GetRaisedException();

    PyObject *os_mod = PyImport_ImportModule("os");
    if (os_mod != NULL) {
        if (fd >= 0) {
            PyObject *res = PyObject_CallMethod(os_mod, "close", "i", fd);
            Py_XDECREF(res);
            PyErr_Clear();
        }
        if (filename != NULL) {
            PyObject *res = PyObject_CallMethod(os_mod, "unlink", "O", filename);
            Py_XDECREF(res);
            PyErr_Clear();
        }
        Py_DECREF(os_mod);
    }
    PyErr_Clear();

    if (exc != NULL) {
        PyErr_SetRaisedException(exc);
    }
}

static PyObject *
read_dbc(PyObject *self, PyObject *args, PyObject *kwds) {
    static char *kwlist[] = {"input_file", "max_output_bytes", NULL};
    PyObject   *result = NULL;
    const char *input_file;
    PyObject   *max_bytes_obj = NULL;
    int         has_explicit_cap = 0;
    int         unlimited = 0;
    uint64_t    explicit_cap = 0;

    FILE       *input = NULL;
    FILE       *output = NULL;
    int         output_fd = -1;
    PyObject   *tempfile_mod = NULL;
    PyObject   *mkstemp_res = NULL;
    PyObject   *output_filename = NULL; /* borrowed from mkstemp_res */
    PyObject   *dbf_mod = NULL;
    PyObject   *dbf_cls = NULL;
    PyObject   *load_key = NULL;
    PyObject   *kwnames = NULL;

    if (!PyArg_ParseTupleAndKeywords(args, kwds, "s|O", kwlist, &input_file, &max_bytes_obj))
        return NULL;

    if (parse_max_output_bytes(max_bytes_obj, &has_explicit_cap, &unlimited, &explicit_cap) < 0)
        return NULL;

    input = fopen(input_file, "rb");
    if (input == NULL) {
        PyErr_SetFromErrnoWithFilename(DatasusError, input_file);
        goto clean_read_dbc;
    }

    tempfile_mod = PyImport_ImportModule("tempfile");
    if (tempfile_mod == NULL) {
        goto clean_read_dbc;
    }

    mkstemp_res = PyObject_CallMethod(tempfile_mod, "mkstemp", NULL);
    if (mkstemp_res == NULL) {
        goto clean_read_dbc;
    }

    if (!PyTuple_Check(mkstemp_res)) {
        PyErr_SetString(DatasusError, "tempfile.mkstemp() returned an unexpected value");
        goto clean_read_dbc;
    }
    if (!PyArg_ParseTuple(mkstemp_res, "iO", &output_fd, &output_filename)) {
        goto clean_read_dbc;
    }

    output = fdopen(output_fd, "wb");
    if (output == NULL) {
        PyErr_SetFromErrno(DatasusError);
        goto clean_read_dbc;
    }
    output_fd = -1; /* owned by output FILE* now */

    int ret = _decompress(input, output, has_explicit_cap, unlimited, explicit_cap);
    int close_rc = fclose(output);
    output = NULL;

    if (ret != 0 || PyErr_Occurred()) {
        goto clean_read_dbc;
    }
    if (close_rc != 0) {
        PyErr_SetFromErrno(DatasusError);
        goto clean_read_dbc;
    }

    dbf_mod = PyImport_ImportModule("dbfread");
    if (dbf_mod == NULL) {
        goto clean_read_dbc;
    }

    dbf_cls = PyObject_GetAttrString(dbf_mod, "DBF");
    if (dbf_cls == NULL) {
        goto clean_read_dbc;
    }

    load_key = PyUnicode_FromString("load");
    kwnames = (load_key != NULL) ? PyTuple_Pack(1, load_key) : NULL;
    if (kwnames == NULL) {
        goto clean_read_dbc;
    }

    PyObject *call_args[2] = { output_filename, Py_True };
    result = PyObject_Vectorcall(dbf_cls, call_args, 1, kwnames);

clean_read_dbc:
    if (input != NULL) {
        fclose(input);
    }
    if (output != NULL) {
        fclose(output);
    }
    cleanup_temp_preserving_error(output_fd, output_filename);

    Py_XDECREF(kwnames);
    Py_XDECREF(load_key);
    Py_XDECREF(dbf_cls);
    Py_XDECREF(dbf_mod);
    Py_XDECREF(mkstemp_res);
    Py_XDECREF(tempfile_mod);

    return result;
}
