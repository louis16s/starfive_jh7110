/* A pbuffer and two pixels distinguish a draw from detection or a clear. */
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <stdio.h>
#include <string.h>

static GLuint shader(GLenum type, const char *source)
{
    GLuint handle = glCreateShader(type);
    GLint ok = 0;
    glShaderSource(handle, 1, &source, NULL);
    glCompileShader(handle);
    glGetShaderiv(handle, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[512] = {0};
        glGetShaderInfoLog(handle, sizeof(log), NULL, log);
        fprintf(stderr, "shader: %s\n", log);
        glDeleteShader(handle);
        return 0;
    }
    return handle;
}

static int draw(void)
{
    const char *renderer = (const char *)glGetString(GL_RENDERER);
    static const GLfloat vertices[] = {-1, -1, 1, -1, 0, 1};
    GLubyte inside[4] = {0}, outside[4] = {0};
    GLint linked = 0;
    int result = 1;
    GLuint program = glCreateProgram();
    GLuint vertex = shader(GL_VERTEX_SHADER,
        "attribute vec2 pos; void main(){gl_Position=vec4(pos,0.,1.);}");
    GLuint fragment = shader(GL_FRAGMENT_SHADER,
        "precision mediump float; void main(){gl_FragColor=vec4(0.,1.,0.,1.);}");
    if (!renderer || !vertex || !fragment || !program)
        goto done;
    printf("GL_RENDERER=%s\n", renderer);
    glAttachShader(program, vertex);
    glAttachShader(program, fragment);
    glBindAttribLocation(program, 0, "pos");
    glLinkProgram(program);
    glGetProgramiv(program, GL_LINK_STATUS, &linked);
    if (!linked) {
        char log[512] = {0};
        glGetProgramInfoLog(program, sizeof(log), NULL, log);
        fprintf(stderr, "link: %s\n", log);
        goto done;
    }
    glUseProgram(program);
    glViewport(0, 0, 32, 32);
    glClearColor(0, 0, 1, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, vertices);
    glEnableVertexAttribArray(0);
    glDrawArrays(GL_TRIANGLES, 0, 3);
    glReadPixels(16, 16, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, inside);
    glReadPixels(1, 30, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, outside);
    if (glGetError() != GL_NO_ERROR ||
        inside[0] || inside[1] != 255 || inside[2] ||
        outside[0] || outside[1] || outside[2] != 255) {
        fprintf(stderr, "Unexpected GLES pixel values\n");
        goto done;
    }
    puts("GLES draw and readback OK");
    if (!strcasestr(renderer, "powervr") && !strcasestr(renderer, "rogue") &&
        !strcasestr(renderer, "bxe")) {
        fprintf(stderr, "No PowerVR renderer detected\n");
        result = 3;
    } else {
        result = 0;
    }
done:
    glDeleteProgram(program);
    glDeleteShader(vertex);
    glDeleteShader(fragment);
    return result;
}

int main(void)
{
    const EGLint config_attrs[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8,
        EGL_BLUE_SIZE, 8, EGL_NONE};
    const EGLint surface_attrs[] = {EGL_WIDTH, 32, EGL_HEIGHT, 32, EGL_NONE};
    const EGLint context_attrs[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    EGLDisplay display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    EGLSurface surface = EGL_NO_SURFACE;
    EGLContext context = EGL_NO_CONTEXT;
    EGLConfig config;
    EGLint count = 0;
    int result = 1;
    if (display == EGL_NO_DISPLAY || !eglInitialize(display, NULL, NULL) ||
        !eglBindAPI(EGL_OPENGL_ES_API) ||
        !eglChooseConfig(display, config_attrs, &config, 1, &count) || !count)
        goto done;
    surface = eglCreatePbufferSurface(display, config, surface_attrs);
    context = eglCreateContext(display, config, EGL_NO_CONTEXT, context_attrs);
    if (surface == EGL_NO_SURFACE || context == EGL_NO_CONTEXT ||
        !eglMakeCurrent(display, surface, surface, context))
        goto done;
    result = draw();
    eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
done:
    if (result == 1)
        fprintf(stderr, "EGL/GLES check failed (EGL 0x%x)\n", eglGetError());
    if (context != EGL_NO_CONTEXT)
        eglDestroyContext(display, context);
    if (surface != EGL_NO_SURFACE)
        eglDestroySurface(display, surface);
    if (display != EGL_NO_DISPLAY)
        eglTerminate(display);
    return result;
}
