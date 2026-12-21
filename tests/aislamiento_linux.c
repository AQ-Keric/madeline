/* Inicia CPython con seccomp activo, sin necesitar exec para sus auxiliares. */
#define _GNU_SOURCE
#include <Python.h>
#include <errno.h>
#include <linux/sched.h>
#include <seccomp.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <unistd.h>

enum { AUXILIARES = 24 };

struct trabajador {
    pid_t pid;
    int entrada;
    int salida;
    int error;
};

static void fallo(const char *operacion)
{
    perror(operacion);
    exit(EXIT_FAILURE);
}

static void regla(int rc)
{
    if (rc < 0) {
        errno = -rc;
        fallo("seccomp");
    }
}

static void restringir(void)
{
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == -1)
        fallo("no_new_privs");
    scmp_filter_ctx filtro = seccomp_init(SCMP_ACT_ALLOW);
    if (!filtro)
        fallo("seccomp: crear política");

    int llamadas[] = {
        SCMP_SYS(execve), SCMP_SYS(execveat), SCMP_SYS(fork), SCMP_SYS(vfork),
        SCMP_SYS(connect), SCMP_SYS(sendmsg), SCMP_SYS(sendmmsg),
        SCMP_SYS(ptrace), SCMP_SYS(pidfd_getfd), SCMP_SYS(setns), SCMP_SYS(unshare),
        SCMP_SYS(process_vm_readv), SCMP_SYS(process_vm_writev),
        SCMP_SYS(io_uring_setup), SCMP_SYS(io_uring_enter), SCMP_SYS(io_uring_register),
    };
    for (size_t i = 0; i < sizeof(llamadas) / sizeof(llamadas[0]); ++i)
        regla(seccomp_rule_add(filtro, SCMP_ACT_ERRNO(EPERM), llamadas[i], 0));

    /* Los hilos son necesarios; glibc vuelve a clone si clone3 no existe. */
    regla(seccomp_rule_add(filtro, SCMP_ACT_ERRNO(ENOSYS), SCMP_SYS(clone3), 0));
    regla(seccomp_rule_add(filtro, SCMP_ACT_ERRNO(EPERM), SCMP_SYS(clone), 1,
                          SCMP_A0(SCMP_CMP_MASKED_EQ, CLONE_THREAD, 0)));
    /* Los socketpair de asyncio usan send() sin indicar destino. */
    regla(seccomp_rule_add(filtro, SCMP_ACT_ERRNO(EPERM), SCMP_SYS(sendto), 1,
                          SCMP_A4(SCMP_CMP_NE, 0)));
    regla(seccomp_load(filtro));
    seccomp_release(filtro);
}

static void trabajador_python(const char *interprete, int entrada, int salida, int error)
{
    if (dup2(salida, STDOUT_FILENO) == -1 || dup2(error, STDERR_FILENO) == -1
            || dup2(entrada, STDIN_FILENO) == -1)
        fallo("redireccionar auxiliar");
    close(entrada);
    close(salida);
    close(error);
    restringir();
    char *codigo = NULL;
    size_t capacidad = 0;
    if (getdelim(&codigo, &capacidad, '\0', stdin) < 0)
        _exit(feof(stdin) ? 0 : 1);
    char *argv[] = {
        (char *)interprete, "-I", "-S", "-B", "/madeline/tests/suite_aislada.py",
        "--auxiliar", codigo, NULL,
    };
    int estado = Py_BytesMain(7, argv);
    free(codigo);
    exit(estado);
}

static struct trabajador crear_trabajador(const char *interprete,
                                          const struct trabajador *anteriores, int cantidad)
{
    int canal[2];
    if (pipe(canal) == -1)
        fallo("crear canal del auxiliar");
    int salida = memfd_create("madeline-stdout", MFD_CLOEXEC);
    int error = memfd_create("madeline-stderr", MFD_CLOEXEC);
    if (salida == -1 || error == -1)
        fallo("crear salida del auxiliar");

    pid_t pid = fork();
    if (pid == -1)
        fallo("crear auxiliar");
    if (pid == 0) {
        close(canal[1]);
        for (int i = 0; i < cantidad; ++i) {
            close(anteriores[i].entrada);
            close(anteriores[i].salida);
            close(anteriores[i].error);
        }
        trabajador_python(interprete, canal[0], salida, error);
    }
    close(canal[0]);
    return (struct trabajador){pid, canal[1], salida, error};
}

int main(int argc, char **argv)
{
    if (argc < 2)
        return EXIT_FAILURE;
    if (setenv("MADELINE_PRUEBAS_LINUX", "1", 1) == -1)
        fallo("activar entorno de pruebas");

    /* Cada hijo espera código antes de iniciar un CPython limpio. Los hijos
       pertenecen al proceso de la suite y no heredan los canales de sus pares. */
    struct trabajador trabajadores[AUXILIARES];
    char lista[AUXILIARES * 64];
    size_t longitud = 0;
    for (int i = 0; i < AUXILIARES; ++i) {
        struct trabajador h = crear_trabajador(argv[1], trabajadores, i);
        trabajadores[i] = h;
        int n = snprintf(lista + longitud, sizeof(lista) - longitud, "%d,%d,%d,%d;",
                         h.pid, h.entrada, h.salida, h.error);
        if (n < 0 || (size_t)n >= sizeof(lista) - longitud)
            fallo("registrar auxiliares");
        longitud += (size_t)n;
    }
    if (setenv("MADELINE_AUXILIARES", lista, 1) == -1)
        fallo("exportar descriptores de auxiliares");
    restringir();
    return Py_BytesMain(argc - 1, argv + 1);
}
