from django.db import migrations, models


class Migration(migrations.Migration):
    """The Tutor as a coach: the singer's goals, structured answers, sing-it-back checks."""

    dependencies = [("voxscore", "0006_pitch_profile")]

    operations = [
        migrations.AddField(model_name="profile", name="goals",
                            field=models.JSONField(blank=True, default=dict)),
        migrations.AddField(model_name="tutormessage", name="sections",
                            field=models.JSONField(blank=True, default=dict)),
        migrations.AddField(model_name="tutormessage", name="checks",
                            field=models.JSONField(blank=True, default=list)),
        migrations.AlterField(model_name="practicesession", name="kind",
                              field=models.CharField(choices=[("tuner", "Tuner"), ("warmup", "Warmup"),
                                                              ("studio", "Studio"), ("tutor", "Tutor check")],
                                                     max_length=10)),
    ]
