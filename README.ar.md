<h2>Open WebUI</h2>

<p>Open WebUI هو <a href="https://docs.openwebui.com/"><strong>بيت للذكاء الاصطناعي</strong></a>: منصة قابلة للتوسعة وسهلة الاستخدام تستضيفها بنفسك، ومصممة للعمل بالكامل دون اتصال بالإنترنت. اربط النماذج المحلية عبر Ollama، أو استخدم واجهات API المتوافقة مع OpenAI للنماذج المحلية والسحابية، أو أضف الوكلاء عبر <a href="https://docs.openwebui.com/features/open-terminal/agents">Agent Client Protocol (ACP)</a>.</p>

[English](README.md) |
[简体中文](README.zh.md) |
[繁體中文](README.zht.md) |
[한국어](README.ko.md) |
[Deutsch](README.de.md) |
[Español](README.es.md) |
[Français](README.fr.md) |
[Italiano](README.it.md) |
[Dansk](README.da.md) |
[日本語](README.ja.md) |
[Polski](README.pl.md) |
[Русский](README.ru.md) |
[Bosanski](README.bs.md) |
[العربية](README.ar.md) |
[Norsk](README.no.md) |
[Português (Brasil)](README.br.md) |
[ไทย](README.th.md) |
[Türkçe](README.tr.md) |
[Українська](README.uk.md) |
[বাংলা](README.bn.md) |
[Ελληνικά](README.gr.md) |
[Tiếng Việt](README.vi.md)

[![عرض توضيحي لـ Open WebUI](https://cdn.openwebui.com/open-webui-demo.gif)](https://docs.openwebui.com/)

![GitHub stars](https://img.shields.io/github/stars/open-webui/open-webui?style=social)
![GitHub forks](https://img.shields.io/github/forks/open-webui/open-webui?style=social)
![GitHub watchers](https://img.shields.io/github/watchers/open-webui/open-webui?style=social)
![GitHub repo size](https://img.shields.io/github/repo-size/open-webui/open-webui)
![GitHub language count](https://img.shields.io/github/languages/count/open-webui/open-webui)
![GitHub top language](https://img.shields.io/github/languages/top/open-webui/open-webui)
![GitHub last commit](https://img.shields.io/github/last-commit/open-webui/open-webui?color=red)
[![Discord](https://img.shields.io/badge/Discord-Open_WebUI-blue?logo=discord&logoColor=white)](https://discord.gg/5rJgQTnV4s)
[![](https://img.shields.io/static/v1?label=Sponsor&message=Support&logo=GitHub&color=%23fe8e86)](https://github.com/sponsors/open-webui)

[استكشف Open WebUI →](https://docs.openwebui.com/)

### هذا الفورك

يعتمد هذا الفورك على Open WebUI الأصلي ويضيف مجموعة صغيرة من الميزات الموجهة للاستضافة الذاتية على موارد محدودة مع خدمات النماذج الخارجية:

- **صورة Docker خفيفة مخصصة** (`Dockerfile.custom`): تزيل بيئات تشغيل النماذج المحلية (`torch` و`transformers` و`sentence-transformers` وWhisper وRapidOCR وOpenCV) مع الحفاظ على محمّلات المستندات المحلية وChroma. يجب أن تستخدم التضمينات وإعادة الترتيب والتعرف على الكلام/توليده والرؤية خدمات خارجية. يمكن لسير العمل **Custom Docker Image** بناء صور متعددة المعماريات (`amd64`/`arm64`) يدويًا ودفع `ghcr.io/<owner>/<repo>:custom`. راجع [custom-lightweight-image.md](docs/deployment/custom-lightweight-image.md).
- **RAG لصور الصفحات في ملفات PDF الممسوحة ضوئيًا**: يتم تلخيص الصفحات الممسوحة باستخدام نموذج رؤية عند الفهرسة، وتُرفق صور الصفحات المسترجعة بطلب نموذج الرؤية دون حفظها في سجل المحادثة. يمكن ضبطه عبر إعدادات `RAG_PAGE_IMAGES_*`.
- **تحسين الصور الصادرة**: تصغير وإعادة ترميز الصور المضمنة اختياريًا قبل إرسالها إلى مزودي النماذج مع الحفاظ على الملفات الأصلية والمعاينات. معطّل افتراضيًا. راجع [model-image-optimization.md](docs/features/model-image-optimization.md).
- **شريط سجل الرسائل**: شريط قابل للسحب لرسائل المستخدم على الجانب الأيسر من المحادثة مع معاينة والانتقال إلى الرسالة، ويمكن تفعيله أو تعطيله وإخفاؤه تلقائيًا من إعدادات الواجهة.
- **صور مصغرة مدمجة لمرفقات الصور** في رسائل المحادثة.

**مناسب لـ**: المستضيفين ذاتيًا على NAS أو Raspberry Pi أو أجهزة ARM الذين يستخدمون واجهات AI خارجية بدلًا من بيئات النماذج المحلية؛ ومن يحتاجون إلى استرجاع ملفات PDF الممسوحة بواسطة نموذج رؤية؛ ومن لديهم اتصال بطيء وسجل محادثات مليء بالصور؛ والمستخدمين المكثفين للمحادثات الطويلة الذين يتنقلون بين الرسائل.

**القيود**: لا تتضمن الصورة المخصصة نماذج تضمين/إعادة ترتيب محلية، ولا Whisper محليًا للتعرف على الكلام/توليده، ولا OCR محليًا. اضبط الخدمات الخارجية قبل استخدام ميزات قاعدة المعرفة في هذه الصورة.

### التثبيت

#### Python

يتطلب Python 3.12.

```bash
pip install open-webui
open-webui serve
```

ثم افتح [http://localhost:8080](http://localhost:8080).

#### Docker

```bash
docker run -d -p 3000:8080 --add-host=host.docker.internal:host-gateway -v open-webui:/app/backend/data --name open-webui --restart always ghcr.io/open-webui/open-webui:main
```

ثم افتح [http://localhost:3000](http://localhost:3000).

| وسم الصورة | المحتوى                                                                  |
| ---------- | ------------------------------------------------------------------------ |
| `:main`    | صورة قياسية تتضمن اعتماديات الذكاء الاصطناعي المحلي                      |
| `:slim`    | صورة خفيفة تستخدم خدمات خارجية للتضمينات واستخراج محتوى المستندات والصوت |
| `:cuda`    | Open WebUI مع تسريع CUDA                                                 |
| `:ollama`  | Open WebUI مرفقًا معه Ollama                                             |
| `:dev`     | أحدث نسخة تطوير                                                          |

أضف هذه الخيارات إلى `docker run` قبل اسم الصورة حسب الحاجة:

| الخيار                                               | الغرض                                                                                                 |
| ---------------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| `-e OLLAMA_BASE_URL=http://your-ollama-server:11434` | الاتصال بـ Ollama على خادم آخر                                                                        |
| `-e OPENAI_API_KEY=your_secret_key`                  | تعيين مفتاح API الخاص بك لدى OpenAI                                                                   |
| `-e HF_HUB_OFFLINE=1`                                | تعطيل تنزيل نماذج Hugging Face للاستخدام دون اتصال                                                    |
| `--gpus all`                                         | تمكين الوصول إلى وحدة معالجة الرسوميات Nvidia مع `:cuda` أو `:ollama`؛ يتطلب Nvidia Container Toolkit |

راجع [دليل التثبيت باستخدام Docker](https://docs.openwebui.com/getting-started/quick-start/) للاطلاع على خطوات الإعداد وخيارات الضبط.

#### تطبيق سطح المكتب

[نزّل تطبيق سطح المكتب الأصلي](https://github.com/open-webui/desktop) لأنظمة macOS وWindows وLinux.

[اقرأ الوثائق →](https://docs.openwebui.com/getting-started/)

### المنظومة

- [Open Terminal](https://github.com/open-webui/open-terminal) / [Terminals (Enterprise)](https://github.com/open-webui/terminals): طبقة التنفيذ التي تجعل Open WebUI بيئة متكاملة للوكلاء، مع تنسيق مؤسسي لمساحات عمل منفصلة لكل مستخدم.
- [Knowledge Base Sync (oikb)](https://github.com/open-webui/oikb): اعكس المجلدات والمستودعات وحاويات التخزين ومواقع الويكي في قواعد معرفة Open WebUI باستخدام المزامنة التزايدية.
- [Open WebUI Computer](https://github.com/open-webui/computer): حاسوبك في أي متصفح: الملفات والمحرر والطرفية وGit ووكلاء الذكاء الاصطناعي الاختياريون، جميعها تعمل على جهازك الفعلي.

راجع [وثائق المنظومة](https://docs.openwebui.com/ecosystem/) لمزيد من التفاصيل.

### استكشاف الأخطاء والتحديثات

راجع [دليل استكشاف الأخطاء](https://docs.openwebui.com/troubleshooting/) لحل مشكلات الاتصال، و[دليل التحديث](https://docs.openwebui.com/getting-started/updating) لتحديث تثبيتك.

### الوثائق

راجع [الوثائق](https://docs.openwebui.com/) للإعداد والاستخدام، و[خارطة الطريق](https://docs.openwebui.com/roadmap/) للاطلاع على الأعمال المخطط لها.

لإعداد Docker Compose أو Kubernetes أو غيرهما، راجع [وثائق التثبيت](https://docs.openwebui.com/getting-started/).

### الدعم

[افتح بلاغًا](https://github.com/open-webui/open-webui/issues) أو [ابدأ نقاشًا](https://github.com/open-webui/open-webui/discussions).

تجدنا على [Reddit](https://www.reddit.com/r/OpenWebUI/) و[X](https://x.com/OpenWebUI) و[Discord](https://discord.gg/5rJgQTnV4s).

### الأمان

أبلغ عن الثغرات بسرية عبر [GitHub Security Advisories](https://github.com/open-webui/open-webui/security). تُقبل البلاغات الأمنية عبر GitHub فقط.

### سجل النجوم

<a href="https://star-history.com/#open-webui/open-webui&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date" />
    <img alt="مخطط سجل النجوم" src="https://api.star-history.com/svg?repos=open-webui/open-webui&type=Date" />
  </picture>
</a>

#### الترخيص

يتضمن كودًا يخضع لترخيص Open WebUI License الذي يشترط الحفاظ على هوية Open WebUI التجارية، ومساهمات سابقة تخضع لتراخيصها الأصلية. راجع [LICENSE](./LICENSE) و[LICENSE_HISTORY](./LICENSE_HISTORY) للاطلاع على الشروط والسجل.

[المؤسسات](https://docs.openwebui.com/enterprise) · [الوظائف](https://careers.openwebui.com/) · [الرعاية](https://github.com/sponsors/open-webui)

أنشأه [Timothy Jaeryang Baek](https://github.com/tjbck).
