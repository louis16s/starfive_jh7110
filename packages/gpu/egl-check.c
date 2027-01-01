/* Exercise the display's GBM path for Xorg, or a pbuffer for applications. */
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <fcntl.h>
#include <gbm.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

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
    if (strcasestr(renderer, "llvmpipe") || strcasestr(renderer, "softpipe") ||
        strcasestr(renderer, "software rasterizer") ||
        (!strcasestr(renderer, "powervr") && !strcasestr(renderer, "rogue") &&
         !strcasestr(renderer, "bxe"))) {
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

static int extension(const char *list, const char *name)
{
    size_t len = strlen(name);
    for (const char *p = list; p && (p = strstr(p, name)); p += len)
        if ((p == list || p[-1] == ' ') && (!p[len] || p[len] == ' '))
            return 1;
    return 0;
}

/* Match Debian Xorg's glamor GLES requirements. Rendering to an ordinary
 * pbuffer does not prove that KMS scanout buffers can be imported as images. */
static int scanout(EGLDisplay display, struct gbm_device *device)
{
    const char *gl = (const char *)glGetString(GL_EXTENSIONS);
    PFNEGLCREATEIMAGEKHRPROC create_image =
        (PFNEGLCREATEIMAGEKHRPROC)eglGetProcAddress("eglCreateImageKHR");
    PFNEGLDESTROYIMAGEKHRPROC destroy_image =
        (PFNEGLDESTROYIMAGEKHRPROC)eglGetProcAddress("eglDestroyImageKHR");
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC bind_image =
        (PFNGLEGLIMAGETARGETTEXTURE2DOESPROC)eglGetProcAddress("glEGLImageTargetTexture2DOES");
    if (!create_image || !destroy_image || !bind_image ||
        !extension(gl, "GL_OES_EGL_image") ||
        !extension(gl, "GL_EXT_texture_format_BGRA8888") ||
        !extension(gl, "GL_OES_texture_border_clamp") ||
        !(extension(gl, "GL_OES_vertex_array_object") ||
          extension(gl, "GL_ARB_vertex_array_object"))) {
        fprintf(stderr, "Missing Xorg glamor GLES extensions\n");
        return 1;
    }
    struct gbm_bo *bo = gbm_bo_create(device, 32, 32, GBM_FORMAT_XRGB8888,
                                      GBM_BO_USE_RENDERING | GBM_BO_USE_SCANOUT);
    if (!bo) {
        fprintf(stderr, "Cannot allocate a GBM scanout buffer\n");
        return 1;
    }
    EGLImageKHR image = create_image(display, EGL_NO_CONTEXT, EGL_NATIVE_PIXMAP_KHR,
                                     (EGLClientBuffer)bo, NULL);
    int result = 1;
    if (image != EGL_NO_IMAGE_KHR) {
        GLuint texture = 0, fbo = 0;
        glGenTextures(1, &texture);
        glBindTexture(GL_TEXTURE_2D, texture);
        bind_image(GL_TEXTURE_2D, image);
        glGenFramebuffers(1, &fbo);
        glBindFramebuffer(GL_FRAMEBUFFER, fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0,
                               GL_TEXTURE_2D, texture, 0);
        if (fbo && texture && glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE)
            result = draw();
        glDeleteFramebuffers(1, &fbo);
        glDeleteTextures(1, &texture);
        destroy_image(display, image);
    }
    gbm_bo_destroy(bo);
    return result;
}

int main(int argc, char **argv)
{
    const EGLint config_attrs[] = {EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_SURFACE_TYPE, argc == 1 ? EGL_PBUFFER_BIT : 0, EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8,
        EGL_BLUE_SIZE, 8, EGL_NONE};
    const EGLint surface_attrs[] = {EGL_WIDTH, 32, EGL_HEIGHT, 32, EGL_NONE};
    const EGLint context_attrs[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    EGLDisplay display = EGL_NO_DISPLAY;
    struct gbm_device *device = NULL;
    int fd = -1;
    EGLSurface surface = EGL_NO_SURFACE;
    EGLContext context = EGL_NO_CONTEXT;
    EGLConfig config;
    EGLint count = 0;
    int result = 1;
    if (argc == 1) {
        display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    } else if (argc == 3 && !strcmp(argv[1], "--gbm")) {
        PFNEGLGETPLATFORMDISPLAYEXTPROC get_display =
            (PFNEGLGETPLATFORMDISPLAYEXTPROC)eglGetProcAddress("eglGetPlatformDisplayEXT");
        fd = open(argv[2], O_RDWR | O_CLOEXEC);
        if (fd < 0) {
            perror(argv[2]);
            goto done;
        }
        if (!get_display || !(device = gbm_create_device(fd)))
            goto done;
        display = get_display(EGL_PLATFORM_GBM_KHR, device, NULL);
    } else {
        fprintf(stderr, "usage: egl-check [--gbm /dev/dri/cardN]\n");
        return 2;
    }
    if (display == EGL_NO_DISPLAY || !eglInitialize(display, NULL, NULL) ||
        !eglBindAPI(EGL_OPENGL_ES_API) ||
        !eglChooseConfig(display, config_attrs, &config, 1, &count) || !count)
        goto done;
    if (device) {
        if (!extension(eglQueryString(display, EGL_EXTENSIONS), "EGL_KHR_surfaceless_context"))
            goto done;
    } else {
        surface = eglCreatePbufferSurface(display, config, surface_attrs);
        if (surface == EGL_NO_SURFACE)
            goto done;
    }
    context = eglCreateContext(display, config, EGL_NO_CONTEXT, context_attrs);
    if (context == EGL_NO_CONTEXT ||
        !eglMakeCurrent(display, surface, surface, context))
        goto done;
    result = device ? scanout(display, device) : draw();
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
    if (device)
        gbm_device_destroy(device);
    if (fd >= 0)
        close(fd);
    return result;
}
