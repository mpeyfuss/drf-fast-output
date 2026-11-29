"""Automatic single-object fallback, nested-list dispatch, and schema inspection safety."""

import inspect
from unittest.mock import patch

import pytest
from django.test import override_settings
from rest_framework import serializers

from drf_fast_output import (
    FastListSerializer,
    FastModelSerializer,
    FastOutputMixin,
    FastSerializer,
    compiler,
    fast_output,
)


class Item(serializers.Serializer):
    name = serializers.CharField()


class Group(serializers.Serializer):
    items = Item(many=True)


class Detail(FastSerializer):
    group = Group()


def test_single_skips_compiler():
    with patch.object(compiler, "get_row", side_effect=AssertionError("compiled")):
        assert fast_output(Item)({"name": "one"}).data == {"name": "one"}


def test_nested_plain_lists_stay_fast():
    data = {"group": {"items": [{"name": str(i)} for i in range(200)]}}
    ser = Detail(data)
    with patch.object(compiler, "get_row", wraps=compiler.get_row) as compile_row:
        assert ser.data == data
    group = ser.fields["group"]
    assert isinstance(group, serializers.Serializer)
    items = group.fields["items"]
    assert isinstance(items, FastListSerializer)
    child = items.child
    assert compile_row.call_args_list == [((child,),)]
    assert "_fast_output_compiled" not in ser.__dict__
    # Class declarations and other DRF instances must remain untouched.
    assert type(Group().fields["items"]) is serializers.ListSerializer
    assert type(Detail._declared_fields["group"]) is Group


def test_force_single_compilation():
    class Forced(FastSerializer):
        fast_output_single = True
        name = serializers.CharField()

    ser = Forced({"name": "one"})
    assert ser.data == {"name": "one"}
    assert "_fast_output_compiled" in ser.__dict__


@pytest.mark.parametrize("count", [0, 1, 9, 10])
def test_nested_list_threshold(count):
    data = {"group": {"items": [{"name": str(i)} for i in range(count)]}}
    with patch.object(compiler, "get_row", wraps=compiler.get_row) as compile_row:
        assert Detail(data).data == data
    assert compile_row.call_count == (1 if count >= 10 else 0)


def test_nested_generator_is_not_consumed_ahead():
    ser = Detail()
    seen = []

    def rows():
        yield {"name": "first"}
        seen.append("advanced")
        yield {"name": "second"}

    real_get_row = compiler.get_row

    def compile_row(child):
        assert seen == []
        return real_get_row(child)

    with patch.object(compiler, "get_row", side_effect=compile_row):
        assert ser.to_representation({"group": {"items": rows()}}) == {
            "group": {"items": [{"name": "first"}, {"name": "second"}]}
        }
    assert seen == ["advanced"]


def test_custom_list_is_preserved():
    class CustomList(serializers.ListSerializer):
        def to_representation(self, data):
            return ["custom"]

    class CustomItem(Item):
        class Meta:
            list_serializer_class = CustomList

    class Parent(FastSerializer):
        items = CustomItem(many=True)

    assert Parent({"items": [{"name": "one"}]}).data == {"items": ["custom"]}
    assert type(Parent().fields["items"]) is CustomList


def test_opted_out_parent_does_not_adapt_fields():
    class OptedOut(Detail):
        class Meta:
            fast_output = False

    ser = OptedOut({"group": {"items": [{"name": "one"}]}})
    assert ser.data == {"group": {"items": [{"name": "one"}]}}
    assert type(ser.fields["group"]) is Group


def test_opted_out_nested_serializer_is_not_adapted():
    class OptedOutGroup(Group):
        class Meta:
            fast_output = False

    class Parent(FastSerializer):
        group = OptedOutGroup()

    ser = Parent({"group": {"items": [{"name": "one"}]}})
    assert ser.data == {"group": {"items": [{"name": "one"}]}}
    assert type(ser.fields["group"]) is OptedOutGroup


def test_disabled_nested_lists_do_not_compile():
    data = {"group": {"items": [{"name": str(i)} for i in range(20)]}}
    ser = Detail()
    assert ser.to_representation(data) == data
    group = ser.fields["group"]
    assert isinstance(group, serializers.Serializer)
    assert isinstance(group.fields["items"], FastListSerializer)
    with (
        override_settings(DRF_FAST_OUTPUT={"ENABLED": False}),
        patch.object(compiler, "get_row", side_effect=AssertionError("compiled")),
    ):
        assert ser.to_representation(data) == data

    # First rendered while disabled: fields stay unadapted until re-enabled.
    fresh = Detail()
    with (
        override_settings(DRF_FAST_OUTPUT={"ENABLED": False}),
        patch.object(compiler, "get_row", side_effect=AssertionError("compiled")),
    ):
        assert fresh.to_representation(data) == data
    assert type(fresh.fields["group"]) is Group
    with patch.object(compiler, "get_row", wraps=compiler.get_row) as compile_row:
        assert fresh.to_representation(data) == data
    assert compile_row.call_count == 1


def test_get_fields_does_not_adapt_nested_serializers():
    """Schema inspectors (e.g. drf-spectacular) call get_fields() without rendering."""

    class Parent(FastSerializer):
        group = Group()
        items = Item(many=True)

    ser = Parent()
    assert type(ser.get_fields()["group"]) is Group
    assert type(ser.get_fields()["items"]) is serializers.ListSerializer
    assert type(ser.fields["group"]) is Group
    assert type(ser.fields["items"]) is serializers.ListSerializer
    # Adaptation happens lazily on first render only.
    data = {"group": {"items": [{"name": "a"}]}, "items": [{"name": "b"}]}
    assert ser.to_representation(data) == data
    assert type(ser.fields["group"]) is fast_output(Group)
    assert type(ser.fields["items"]) is FastListSerializer
    # A fresh instance still exposes the untouched classes from get_fields().
    assert type(Parent().get_fields()["group"]) is Group
    assert type(Parent().get_fields()["items"]) is serializers.ListSerializer


def test_nested_adaptation_propagates_after_initial_none():
    ser = Detail()
    assert ser.to_representation({"group": None}) == {"group": None}
    assert type(ser.fields["group"]) is fast_output(Group)
    data = {"group": {"items": [{"name": str(i)} for i in range(20)]}}
    with patch.object(compiler, "get_row", wraps=compiler.get_row) as compile_row:
        assert ser.to_representation(data) == data
    assert compile_row.call_count == 1


def test_fast_output_on_base_serializer_and_custom_super():
    class RawBase(serializers.BaseSerializer):
        def to_representation(self, instance):
            return {"raw": instance}

    assert fast_output(RawBase)("ok").data == {"raw": "ok"}

    class CustomWithSuper(serializers.Serializer):
        group = Group()

        def to_representation(self, instance):
            return {**super().to_representation(instance), "extra": True}

    data = {"group": {"items": [{"name": str(i)} for i in range(20)]}}
    with patch.object(compiler, "get_row", wraps=compiler.get_row) as compile_row:
        assert fast_output(CustomWithSuper)(data).data == {**data, "extra": True}
    assert compile_row.call_count == 1


def test_fast_output_mixin_has_no_docstring():
    """Undocumented subclasses must not inherit a mixin docstring (breaks OpenAPI descriptions)."""

    class Undocumented(FastSerializer):
        name = serializers.CharField()

    class UndocumentedModel(FastModelSerializer):
        pass

    class Documented(serializers.Serializer):
        """User docs."""

        name = serializers.CharField()

    assert FastOutputMixin.__doc__ is None
    assert FastListSerializer.__doc__ is None
    assert FastSerializer.__doc__ is None
    assert FastModelSerializer.__doc__ is None
    assert Undocumented.__doc__ is None
    assert inspect.getdoc(Undocumented) == inspect.getdoc(serializers.Serializer)
    assert inspect.getdoc(UndocumentedModel) == inspect.getdoc(serializers.ModelSerializer)
    assert inspect.getdoc(FastListSerializer) == inspect.getdoc(serializers.ListSerializer)
    assert fast_output(Item).__doc__ is None
    assert inspect.getdoc(fast_output(Item)) == inspect.getdoc(Item)
    assert fast_output(Documented).__doc__ == "User docs."


def test_custom_list_children_compile():
    class MyList(serializers.ListSerializer):
        pass

    class Child(FastSerializer):
        name = serializers.CharField()

        class Meta:
            list_serializer_class = MyList

    rows = [{"name": str(i)} for i in range(3)]
    ser = Child(rows, many=True)
    assert type(ser) is MyList
    assert ser.data == rows
    assert compiler._ROW_ATTR in ser.child.__dict__
    hand_built = serializers.ListSerializer(rows, child=fast_output(Item)())
    assert hand_built.data == rows
    assert compiler._ROW_ATTR in hand_built.child.__dict__
