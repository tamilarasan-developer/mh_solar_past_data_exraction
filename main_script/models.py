from django.db import models


class MaharashtraData(models.Model):
    date = models.DateField()
    time_block = models.IntegerField()

    wind = models.FloatField(null=True, blank=True)
    solar = models.FloatField(null=True, blank=True)
    state_demand = models.FloatField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "maharashtra_data"   # ✅ fixed table name
        unique_together = ('date', 'time_block')