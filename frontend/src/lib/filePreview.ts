// 预览、原图和二创支持的格式不同。服务端返回 can_preview 时以服务端为准。
export const isPdf = (name: string) => /\.pdf$/i.test(name)
export const isOffice = (name: string) => /\.(docx?|pptx?|xlsx?|odt|ods|odp|rtf)$/i.test(name)
export const isOriginalImage = (name: string) => /\.(jpe?g|png)$/i.test(name)
export const isPreviewImage = (name: string) => isOriginalImage(name) || /\.(bmp|gif|webp|tiff?)$/i.test(name)
export const supportsPreview = (name: string, declared?: boolean) =>
  declared ?? (isPreviewImage(name) || isPdf(name) || isOffice(name))
